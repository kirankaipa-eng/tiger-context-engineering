"""ontiq as the analyst's engine: a query in the layer's terms answered by `ontiq serve`, in the layer's shape.

    engine = OntiqEngine(folder, layer, warehouse)          # <folder>/ontiq/ holds biossie's output
    engine.unconverted(metrics) -> [(key, reason)]          # what ontiq has no form for
    engine.query(metrics, by, where, ...) -> (columns, rows, request text)

The spec is docs/powerbi/ONTIQ_SPEC.md, "Answering through ontiq". Columns come back as the layer names
them (`Table[Column]`, `Table[Column]:grain`, metric keys) and periods as the layer writes them (2024,
2024-Q1, 2024-03, dates for week and day), so the tools and the page do not know which engine ran.
"""

from __future__ import annotations

import json
import os
import re
import queue
import time
import subprocess
import threading
from itertools import pairwise
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from .bilayer import BILayer, LayerError, parse_ref

ONTIQ_MARK = "-- ontiq request:"  # the first line of the text a query through ontiq returns
_COL = re.compile(r"\{('(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_ ]*)\[([^\]]+)\]\}")
_TIME = {"dateTime", "date"}


class OntiqEngine:
    def __init__(self, folder: str | Path, layer: BILayer, warehouse, binary: str | None = None):
        out = Path(folder) / "ontiq"
        conv = out / "conversion.yaml"
        if not conv.exists():
            raise LayerError(f"ENGINE=ontiq: no converted model at {out}; run "
                             f"`python -m insurance_context.biossie {folder} --out {out} --ontiq <binary>`")
        self.layer, self.conv = layer, yaml.safe_load(conv.read_text(encoding="utf-8"))
        model = out / self.conv["ossie"]
        doc = yaml.safe_load(model.read_text(encoding="utf-8"))
        self.declares, self.windowed, self.reach = _declared_params(doc), _windowed(doc), _reach(doc)
        self.removals = self.conv.get("removals") or {}  # metric -> {keep: none | filters, dimensions}
        self.computed = self.conv.get("computed") or {}  # parameter -> {kind: values | selected, table, column}
        self.wh = warehouse
        self.cmd = [binary or os.environ.get("ONTIQ_BIN") or "ontiq", "serve", "--stdio", "--model", str(model), *_data_args(warehouse)]
        # a pool of `ontiq serve` sessions (ONTIQ_SESSIONS, default 4): the analyst's steps run in parallel
        self._sessions = [_Session() for _ in range(max(1, int(os.environ.get("ONTIQ_SESSIONS", "4"))))]
        self._free: queue.Queue = queue.LifoQueue()  # the last used first: its process is warm
        for x in reversed(self._sessions):
            self._free.put(x)

    # ------------------------------------------------------------ what ontiq can answer

    def ref(self, key: str) -> dict | None:
        """The ontiq metric reference for a capture key, or None when it has no ontiq form."""
        r, seen = self.conv["metrics"].get(key), set()
        while r and "value_of" in r and r["value_of"] not in seen:  # a display measure asks what it shows
            seen.add(r["value_of"])
            r = self.conv["metrics"].get(r["value_of"])
        if not r or "metric" not in r:
            return None
        return {"metric": r["metric"]} | ({"variation": r["variation"]} if "variation" in r else {})

    def unconverted(self, metrics: list[str]) -> list[tuple[str, str]]:
        out = []
        for k in metrics:
            if self.ref(k) is None:
                r = self.conv["metrics"].get(k) or {}
                out.append((k, r.get("skipped") or r.get("inlined") and "a what-if value, not a measure"
                            or "not in the converted model"))
        return out

    # ------------------------------------------------------------ the request

    def request(self, metrics: list[str], by: list[str] | None = None, where: dict | None = None,
                top: int | None = None, order_by: str | None = None, ascending: bool = False,
                params: dict | None = None, row_filters: dict[str, str] | None = None) -> tuple[dict, list[str]]:
        """The ontiq request for a layer query, and notes the result must carry."""
        by, where, notes = list(by or []), dict(where or {}), []
        req: dict = {"metrics": [], "dimensions": []}
        for i, k in enumerate(metrics):
            r = self.ref(k)
            if r is None:
                raise LayerError(f"{k} has no ontiq form")
            req["metrics"].append(r | {"alias": f"m{i}"})
        for i, d in enumerate(by):
            t, c, g = parse_ref(d)
            req["dimensions"].append({"field": self.field(t, c)} | ({"grain": g} if g else {}) | {"alias": f"d{i}"})
        context, result, rows, time_range = [], [], [], None
        declared = set().union(*(self.declares.get(r["metric"], set()) for r in req["metrics"]))
        computed = {p: c for p, c in self.computed.items() if p in declared}
        listed = {c["table"] for c in computed.values() if c["kind"] == "values"}
        for d in by:
            t = parse_ref(d)[0]
            if t in listed:
                raise LayerError(f"a measure asked reads the list in {t}: filter by {d} instead of grouping by it")
            if any(c["kind"] == "selected" and c["table"] == t for c in computed.values()):
                raise LayerError(f"a measure asked leaves out the {t} in the cell, so each {d} has its own answer: "
                                 f"ask for one {t} at a time (filter by it), or without the {t}")
        asked, where = where, {d: v for d, v in where.items() if parse_ref(d)[0] not in listed}  # spent on the list
        # A filter on a field a requested metric removes as ALL does goes to ontiq's row filter, which an exclude
        # level of detail ignores (as DAX drops it); every other goes to the context filter, which it keeps
        # (ALLSELECTED). A field removed both ways by the metrics asked together cannot be both.
        reached = set().union(*(self.reach.get(r["metric"], {r["metric"]}) for r in req["metrics"]))
        removed = {k: {f for n in reached for f in (self.removals.get(n) or {}).get("dimensions", [])
                       if self.removals[n]["keep"] == k} for k in ("none", "filters")}
        if not any(parse_ref(d)[2] for d in by) and any(r["metric"] in self.windowed for r in req["metrics"]):
            one = [d for d, v in where.items() if parse_ref(d)[2] and not isinstance(v, (list, tuple, set))
                   or parse_ref(d)[2] and len(v) == 1]
            if one:  # a window under one period, not grouped by it: asked by that period, the column dropped
                t, c, g = parse_ref(one[0])
                req["dimensions"].append({"field": self.field(t, c), "grain": g, "alias": "t0"})
        for d, v in where.items():
            t, c, g = parse_ref(d)
            f = self.field(t, c)
            if f in removed["none"] and f in removed["filters"]:
                raise LayerError(f"the measures asked together treat a filter on {d} differently (one drops it, as "
                                 "ALL does; one keeps it, as ALLSELECTED does): ask them in separate steps")
            if not g:
                (rows if f in removed["none"] else context).append(_condition(f, v, self._type(t, c)))
                continue
            if f in removed["none"]:
                raise LayerError(f"a measure asked removes the filter on {parse_ref(d)[0]}[{parse_ref(d)[1]}]; "
                                 f"filter on its periods in a step of their own")
            spans = sorted(_period(p, g) for p in (v if isinstance(v, (list, tuple, set)) else [v]))
            joined = all(a[1] == b[0] for a, b in pairwise(spans))
            grouped = d in by
            if time_range is None and (joined or grouped):
                time_range = {"field": f, "start": spans[0][0].isoformat(), "end": spans[-1][1].isoformat()}
                if not joined:  # the periods asked, not those between them
                    result.append(f"d{by.index(d)} IN ({', '.join(_lit(s, True) for s, _ in spans)})")
            else:
                context.append("(" + " OR ".join(f"({f} >= {_lit(s, True)} AND {f} < {_lit(e, True)})"
                                                 for s, e in spans) + ")")
                if any(self.layer.metrics.get(k, {}).get("time") for k in self._leaves(metrics)):
                    notes.append(f"{d} is not one run of periods, so windows see only the periods asked")
        for cond in (row_filters or {}).values():  # row-level security, on every part that reaches it
            context.append("(" + _COL.sub(lambda m: self.field(_table(m.group(1)), m.group(2)), cond) + ")")
        if rows:
            if len({x.split(".")[0] for x in re.findall(r"\b([a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*)\b", " ".join(rows))}) > 1:
                raise LayerError("filters on columns of several tables that a measure asked removes as ALL does: "
                                 "ask with one of them at a time")
            req["filter"] = " AND ".join(rows)
        o: dict = {}
        if context:
            o["context_filter"] = " AND ".join(context)
        if time_range:
            o["time_range"] = time_range
        if result:
            o["result_filter"] = " AND ".join(result)
        if order_by:
            key = f"m{metrics.index(order_by)}" if order_by in metrics else f"d{by.index(order_by)}" if order_by in by \
                else None
            if key is None:
                raise LayerError(f"order_by {order_by!r} is neither an asked metric nor a grouped column")
            o["order_by"] = [{"key": key, "desc": not ascending}]
        if top is not None:
            o["limit"] = int(top)
        names = {p: (self.conv.get("parameters") or {}).get(p, {}).get("name", p) for p in params or {}}
        bound = {names[p]: v for p, v in (params or {}).items() if names[p] in declared}
        bound |= {p: self.cell_value(c, asked) for p, c in computed.items()}
        if bound:
            o["params"] = bound
        if o:
            req["ontiq"] = o
        return req, notes

    def unbound(self, metrics: list[str], params: dict | None) -> None:
        """Refuses a what-if value nobody chose: a requested metric reads a parameter Power BI has no default for,
        and the question does not bind it (the model's default is only the converter's placeholder). The layer
        refuses the same question."""
        declared = set().union(*(self.declares.get((self.ref(k) or {}).get("metric"), set()) for k in metrics))
        for p, d in (self.conv.get("parameters") or {}).items():
            if d.get("default_assumed") and d.get("name", p) in declared and p not in (params or {}):
                label = (self.layer.spec.get("parameters") or {}).get(p, {}).get("label") or p
                choices = f" (one of {', '.join(map(str, d['allowed']))})" if d.get("allowed") else ""
                raise LayerError(f"the measure reads {label}, which the report gives no default: pass "
                                 f"params={{'{p}': <a value{choices}>}}")

    def cell_value(self, c: dict, where: dict):
        """A computed parameter's value for this question, read from the warehouse: the list's values under the
        question's filters on its table, or the one value of a column the question's filters leave (else 0 or
        "", DAX's BLANK in a comparison)."""
        from .bilayer import _condition, _ident
        t, col_ = c["table"], c["column"]
        conds = [_condition(f"v.{_ident(self.layer._phys(*parse_ref(d)[:2]))}", v)
                 for d, v in where.items() if parse_ref(d)[0] == t and not parse_ref(d)[2]]
        sql = (f"SELECT DISTINCT v.{_ident(self.layer._phys(t, col_))} FROM {self.layer._relation(t)} v"
               + (f" WHERE {' AND '.join(conds)}" if conds else "") + " ORDER BY 1")
        got = [r[0] for r in self.wh.query(sql, limit=10001)[1] if r[0] is not None]
        if c["kind"] == "values":
            if not got:
                raise LayerError(f"no {t}[{col_}] is left under the question's filters, so the list a measure reads "
                                 "is empty (Power BI shows blank)")
            return got
        zero = "" if isinstance(got[0] if got else 0, str) else 0
        return got[0] if len(got) == 1 else zero

    def said(self, message: str) -> str:
        """An ontiq message in the model's own words: `dataset.field` as Table[Column], a metric as its label."""
        cols = {f: c for c, f in self.conv["fields"].items()}
        labels = {r["metric"]: (self.layer.metrics.get(k) or {}).get("label", k)
                  for k, r in self.conv["metrics"].items() if "metric" in r and "variation" not in r}

        def one(m: re.Match) -> str:
            x = m.group(1)
            return cols.get(x) or labels.get(x) or x
        out = re.sub(r"`([^`]+)`", one, message)
        return out[:1].upper() + out[1:]

    def field(self, table: str, column: str) -> str:
        f = self.conv["fields"].get(f"{table}[{column}]")
        if not f:
            raise LayerError(f"{table}[{column}] is not a field of the converted model")
        return f

    def _type(self, table: str, column: str) -> str | None:
        return ((self.layer.tables.get(table) or {}).get("columns") or {}).get(column, {}).get("type")

    def _leaves(self, metrics: list[str]) -> list[str]:
        out = []
        for k in metrics:
            try:
                out += self.layer.leaves(k)
            except Exception:  # noqa: BLE001 - only used to word a note
                out.append(k)
        return out

    # ------------------------------------------------------------ running it

    def query(self, metrics: list[str], by: list[str] | None = None, where: dict | None = None,
              top: int | None = None, order_by: str | None = None, ascending: bool = False,
              params: dict | None = None, row_filters: dict[str, str] | None = None,
              limit: int | None = None) -> tuple[list[str], list[tuple], str, list[str]]:
        """Columns, rows (at most `limit`), the request as text, and notes. Raises LayerError with
        ontiq's code and message when it refuses. Traced as `ontiq.run`."""
        from .telemetry import mark, span
        t = time.monotonic()
        with span("ontiq.run", **{"ontiq.metrics": list(metrics), "ontiq.by": list(by or []),
                                  "ontiq.filters": sorted(where or {}), "ontiq.sessions": len(self._sessions)}) as sp:
            try:
                out = self._query(metrics, by, where, top, order_by, ascending, params, row_filters, limit)
            except LayerError as exc:
                mark(sp, **{"ontiq.ok": False, "ontiq.refused": str(exc)[:300], "ontiq.ms": round((time.monotonic() - t) * 1000)})
                raise
            mark(sp, **{"ontiq.ok": True, "ontiq.rows": len(out[1]), "ontiq.ms": round((time.monotonic() - t) * 1000),
                        "ontiq.warnings": max(0, len(out[3]) - 1)})
            return out

    def _query(self, metrics, by, where, top, order_by, ascending, params, row_filters, limit):
        by = list(by or [])
        self.unbound(metrics, params)
        req, notes = self.request(metrics, by, where, top, order_by, ascending, params, row_filters)
        env = self.send(req)
        if not env.get("ok"):
            d = next((x for x in env.get("diagnostics", []) if x.get("severity") == "error"),
                     (env.get("diagnostics") or [{"code": "?", "message": "no answer"}])[0])
            hint = ""
            if d.get("code") == "K2021":  # a window needs its period as a grouped column
                periods = [x for x in (where or {}) if parse_ref(x)[2]]
                hint = (f"; group by {periods[0]} to see each period" if periods else
                        "; group by a date column with a grain, e.g. Calendar[Date]:month")
            raise LayerError(f"ontiq {d.get('code')}: {d.get('message')}{hint}")
        res = env["result"]
        names = {f"d{i}": d for i, d in enumerate(by)} | {f"m{i}": k for i, k in enumerate(metrics)}
        cols = [names.get(c, c) for c in res["columns"]]
        grains = {f"d{i}": parse_ref(d)[2] for i, d in enumerate(by)}
        times = {f"d{i}": self._type(*parse_ref(d)[:2]) in _TIME for i, d in enumerate(by)}
        keep = [i for i, c in enumerate(res["columns"]) if c != "t0"]  # t0: the period a window was asked by
        cols = [cols[i] for i in keep]
        rows = []
        for r in res["rows"][:limit] if limit else res["rows"]:
            rows.append(tuple(_number(r[i]) if res["columns"][i].startswith("m")
                              else _period_out(r[i], grains.get(res["columns"][i]), times.get(res["columns"][i]))
                              for i in keep))
        foot = ["Computed by ontiq from the converted Power BI model."]
        foot += [self.said(d["message"]) for d in env.get("diagnostics", [])  # what shaped this result (K2xxx), not
                 if d.get("severity") == "warning" and str(d.get("code", "")).startswith("K2")]  # notes on the model
        # what ran: ontiq's own SQL, the request it planned on the first line (marked, so callers can tell)
        text = f"{ONTIQ_MARK} {json.dumps(req)}\n{res.get('sql') or ''}".rstrip()
        return cols, rows, text, foot + notes

    def send(self, req: dict) -> dict:
        """One request on a free session of the pool, waiting for one when all are busy."""
        line = json.dumps({"command": "run", "request": req}) + "\n"
        waited = time.monotonic()
        session = self._free.get()
        from .telemetry import mark
        try:
            from opentelemetry import trace as _t
            mark(_t.get_current_span(), **{"ontiq.pool_wait_ms": round((time.monotonic() - waited) * 1000)})
        except ImportError:
            pass
        try:
            for attempt in (1, 2):  # a session that died is started again, once
                session.start(self.cmd)
                try:
                    session.proc.stdin.write(line)
                    session.proc.stdin.flush()
                    out = session.proc.stdout.readline()
                    if out:
                        return json.loads(out)
                except (BrokenPipeError, OSError):
                    pass
                if session.proc and session.proc.poll() is None:  # it stopped answering: not left running
                    session.proc.kill()
                session.proc = None
                if attempt == 2:
                    raise LayerError("ontiq stopped answering")
            raise AssertionError("unreachable")
        finally:
            self._free.put(session)

    def warm(self) -> None:
        """Starts one session in the background, so the first question does not wait for ontiq to load the model."""
        threading.Thread(target=self._sessions[0].start, args=(self.cmd,), daemon=True).start()

    def close(self) -> None:
        for x in self._sessions:
            x.stop()


class _Session:
    """One `ontiq serve --stdio` process, started on first use and again if it died."""

    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def start(self, cmd: list[str]) -> None:
        with self._lock:
            if self.proc is None or self.proc.poll() is not None:
                self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True)

    def stop(self) -> None:
        with self._lock:
            if self.proc and self.proc.poll() is None:
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
            self.proc = None


def engine_from_env(folder: str | Path, layer: BILayer, warehouse) -> OntiqEngine | None:
    """The ontiq engine when ENGINE=ontiq, else None (the layer answers)."""
    if os.environ.get("ENGINE", "").lower() != "ontiq":
        return None
    binary = os.environ.get("ONTIQ_BIN")
    if not binary or not Path(binary).exists():
        raise LayerError("ENGINE=ontiq: set ONTIQ_BIN to the ontiq binary")
    engine = OntiqEngine(folder, layer, warehouse, binary)
    engine.warm()
    return engine


# ------------------------------------------------------------------ helpers

def _data_args(wh) -> list[str]:
    if wh.kind == "databricks":
        path = wh.http_path or ""
        if "/warehouses/" not in path:
            raise LayerError("ENGINE=ontiq on Databricks: DATABRICKS_HTTP_PATH must end in /warehouses/<id>")
        return ["--databricks", os.environ.get("ONTIQ_DATABRICKS_PROFILE", "DEFAULT"),
                "--warehouse", path.rstrip("/").rsplit("/", 1)[-1]]
    return ["--db", str(wh.target)]


def _reach(doc: dict) -> dict[str, set[str]]:
    """Per ontiq metric, itself and every metric it reads: compose members, a filter's base, a level of detail's
    base, and so on."""
    metrics = {m["name"]: m for m in doc.get("metrics", [])}
    for d in doc.get("datasets", []):
        metrics |= {f"{d['name']}.{m['name']}": m for m in d.get("metrics", [])}

    def reads(name: str) -> list[str]:
        d = next((e["data"] for e in metrics[name].get("nonportable_extensions", []) if e.get("vendor_name") == "ONTIQ"),
                 {})
        out = re.findall(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)?", d["compose"]["expr"]) if "compose" in d else []
        return out + [d[k]["base"] for k in ("filter", "lod") if isinstance(d.get(k), dict) and d[k].get("base")]

    out: dict[str, set[str]] = {}
    for n in metrics:
        seen, todo = set(), [n]
        while todo:
            x = todo.pop()
            if x in seen or x not in metrics:
                continue
            seen.add(x)
            todo += reads(x)
        out[n] = seen
    return out


def _payloads(doc: dict) -> dict[str, dict]:
    metrics = {m["name"]: m for m in doc.get("metrics", [])}
    for d in doc.get("datasets", []):
        metrics |= {f"{d['name']}.{m['name']}": m for m in d.get("metrics", [])}
    return {n: next((e["data"] for e in m.get("nonportable_extensions", []) if e.get("vendor_name") == "ONTIQ"), {})
            for n, m in metrics.items()}


def _declared_params(doc: dict) -> dict[str, set[str]]:
    """Per ontiq metric, the parameters it declares itself or through what it reads."""
    data, reach = _payloads(doc), _reach(doc)
    return {n: {p["name"] for x in r for p in data[x].get("params", [])} for n, r in reach.items()}


def _windowed(doc: dict) -> set[str]:
    """The ontiq metrics that hold a window themselves or through what they read."""
    data, reach = _payloads(doc), _reach(doc)
    return {n for n, r in reach.items() if any("window" in data[x] for x in r)}


def _table(t: str) -> str:
    return t[1:-1].replace("''", "'") if t.startswith("'") else t


def _lit(v, as_date: bool = False) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)) and not as_date:
        return repr(v)
    if isinstance(v, (date, datetime)) or as_date:
        text = v.isoformat() if isinstance(v, (date, datetime)) else str(v)
        return f"TIMESTAMP '{text.replace('T', ' ')}'" if len(text) > 10 else f"DATE '{text}'"
    return "'" + str(v).replace("'", "''") + "'"


def _condition(field: str, value, typ: str | None) -> str:
    is_date = typ in _TIME
    if isinstance(value, (list, tuple, set)):
        vals = [x for x in value if x is not None]
        cond = f"{field} IN ({', '.join(_lit(x, is_date and isinstance(x, str)) for x in vals)})" if vals else ""
        if len(vals) < len(list(value)):
            cond = f"({cond} OR {field} IS NULL)" if cond else f"{field} IS NULL"
        return cond
    if value is None:
        return f"{field} IS NULL"
    return f"{field} = {_lit(value, is_date and isinstance(value, str))}"


def _period(p, grain: str) -> tuple[date, date]:
    """A period as the layer writes it -> [start, end)."""
    s = str(p).strip()
    if grain == "year":
        y = int(s[:4])
        return date(y, 1, 1), date(y + 1, 1, 1)
    if grain == "quarter":
        m = re.fullmatch(r"(\d{4})-?Q([1-4])", s, re.IGNORECASE)
        if not m:
            raise LayerError(f"a quarter is written 2024-Q1, not {s!r}")
        y, q = int(m.group(1)), int(m.group(2))
        return date(y, 3 * q - 2, 1), (date(y, 3 * q + 1, 1) if q < 4 else date(y + 1, 1, 1))
    if grain == "month":
        y, m = int(s[:4]), int(s[5:7])
        return date(y, m, 1), (date(y, m + 1, 1) if m < 12 else date(y + 1, 1, 1))
    d = date.fromisoformat(s[:10])
    if grain == "week":
        d -= timedelta(days=d.weekday())
        return d, d + timedelta(days=7)
    if grain == "day":
        return d, d + timedelta(days=1)
    raise LayerError(f"no period grain {grain!r}")


def _number(v):
    if isinstance(v, str):
        try:
            return int(v) if re.fullmatch(r"-?\d+", v) else float(v)
        except ValueError:
            return v
    return v


def _period_out(v, grain: str | None, is_time: bool):
    """A dimension value from ontiq as the layer writes it."""
    if v is None or not isinstance(v, str) or not (grain or is_time) or not re.match(r"\d{4}-\d{2}-\d{2}", v):
        return v
    d = date.fromisoformat(v[:10])
    if grain == "year":
        return d.year
    if grain == "quarter":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    if grain == "month":
        return v[:7]
    if grain in ("week", "day"):
        return d
    return datetime.fromisoformat(v) if len(v) > 10 else d
