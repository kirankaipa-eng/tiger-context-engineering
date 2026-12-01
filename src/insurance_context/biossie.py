"""Captured Power BI metrics as an Apache Ossie semantic model for the ontiq engine.

    export(layer, out, ontiq=None) -> [Path, ...]
    python -m insurance_context.biossie <capture dir> --out DIR [--ontiq PATH] [--check DIM ...]

The input is the capture (capture.yaml) that `ictx pbi import` writes from a .pbix, .pbit, .bim or
TMDL folder, so DAX is parsed once, by daxcapture, and this module only maps captured shapes to
Ossie with ontiq's `ONTIQ` extensions. Three files:

    <model>.ontiq.yaml   the model ontiq serves: Ossie plus the ONTIQ extensions (windows, level of detail,
                         composes, parameters, inactive relationships, rank variations)
    <model>.ossie.yaml   the portable part alone (no nonportable_extensions), for any Ossie reader
    conversion.yaml      how to ask it: each captured key's ontiq metric (or metric + variation, or the
                         metric a display measure shows), what was not converted and why, every Power BI
                         column's ontiq field, the what-if parameters, and `connect`: how ontiq reaches
                         the data (the capture's stand-in DuckDB, or the Databricks catalog and schema)

How captured shapes become Ossie:

    table                          dataset over the warehouse table; fields keep the Power BI name as label
    join many-to-one / one-to-one  relationship (inactive ones carry ONTIQ active: false)
    aggregation + filters          AGG(x) FILTER (WHERE ...), filters on the aggregated table
    a filter on another table      ONTIQ filter {base, where} over the aggregate as a hidden `<key>_base`
    previous period, DATEADD, ...  ONTIQ window offset (calculation: value)
    year/quarter/month to date     ONTIQ window cumulative, reset at that period
    ALL / REMOVEFILTERS            ONTIQ lod exclude (keep: none, no date level)
    formula over metrics           ONTIQ compose, fill 0 (BLANK + x = x); {$param} becomes PARAM('param')
    RANKX(ALL(T[C]), [m])          a model variation (rank over T[C]); conversion.yaml names it
    display measures (FORMAT ...)  conversion.yaml: value_of the metric they show

Not converted (conversion.yaml says why): scope switches (ISINSCOPE), latest-period VARs, per-row
iterators, ALLSELECTED (keep: filters), date-level removals, RELATED inside an aggregate, a period
shift with a removal or with a filter on another table, and anything that reads one of these.

With `ontiq` (a path to the binary, or ONTIQ_BIN), the model is validated and every metric planned
once; a metric ontiq refuses is dropped with ontiq's diagnostic as the reason, until it loads clean.
A compose or filter metric's plain `expression` is ontiq's own portable expansion (its K1427 fix).
`--check` then compares every metric with the capture's compiler on the capture's pilot.duckdb
(`parity`). The spec is docs/powerbi/ONTIQ_SPEC.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

from .bilayer import BILayer, LayerError, parse_ref, snake

_AGG = {"sum": "SUM({})", "avg": "AVG({})", "min": "MIN({})", "max": "MAX({})", "count": "COUNT({})",
        "count_distinct": "COUNT(DISTINCT {})", "median": "MEDIAN({})"}
_VALUES = re.compile(r"\{values:('(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_ ]*)\[([^\]]+)\]\}")
_COL = re.compile(r"\{('(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_ ]*)\[([^\]]+)\]\}")
_REF = re.compile(r"\{(?:\$([A-Za-z0-9_]+)|\??([a-z0-9_]+))\}")
_TIME_TYPES = {"dateTime", "date"}
_UNITS = {"day", "week", "month", "quarter", "year"}
_ONTIQ = "ONTIQ"


class Skip(Exception):
    """A captured metric with no ontiq form; the message is the reason conversion.yaml gives."""


def _ext(data: dict) -> list[dict]:
    """An ONTIQ entry with its envelope: the grammar version, and every payload key, since each one the
    converter writes changes a number (a consumer that skipped it would compute the plain expression)."""
    return [{"vendor_name": _ONTIQ, "data": {"v": "1.0", "requires": sorted(data)} | data}]


def _payload(d: dict) -> dict:
    return (d.get("nonportable_extensions") or [{}])[0].get("data", {})


class _Model:
    def __init__(self, layer: BILayer, powerbi: bool = True):
        self.layer, self.powerbi = layer, powerbi
        self.datasets: dict[str, dict] = {}   # Power BI table -> Ossie dataset
        self.field: dict[tuple[str, str], str] = {}  # (table, column) -> dataset.field
        self.time_fields: set[str] = set()
        self.relationships: list[dict] = []
        self.notes: list[str] = []
        self.metric_name: dict[str, str] = {}  # capture key -> ontiq metric name
        self.inline: dict[str, tuple[str, list[str]]] = {}  # capture key -> (expr, params): no metric to compose
        self.metrics: dict[str, dict] = {}     # ontiq name -> Ossie metric
        self.variations: dict[str, dict] = {}
        self.result: dict[str, dict] = {}      # capture key -> conversion.yaml entry
        self.params: dict[str, dict] = {}
        self.bases: dict[str, str] = {}        # a filter metric's base SQL -> its hidden metric
        self.computed: dict[str, dict] = {}    # parameter -> how biontiq computes it per question

    # ------------------------------------------------------------ datasets and relationships

    def add_datasets(self) -> None:
        used: set[str] = set()
        for table, t in self.layer.tables.items():
            if not t.get("table"):
                self.notes.append(f"table {table!r} not converted: {t.get('why') or 'no warehouse source'}")
                continue
            name = _unique(snake(table), used)
            fields, fused = [], set()
            for col, c in (t.get("columns") or {}).items():
                fname = _unique(snake(col), fused)
                f = {"name": fname, "label": col, "expression": {"sql": _quote(c.get("column") or col)}}
                if c.get("type") in _TIME_TYPES:
                    f["dimension"] = {"is_time": True}
                    self.time_fields.add(f"{name}.{fname}")
                fields.append(f)
                self.field[(table, col)] = f"{name}.{fname}"
            self.datasets[table] = {"name": name, "source": t["table"], "fields": fields}

    def add_relationships(self) -> None:
        used: set[str] = set()
        keys: dict[str, list[list[str]]] = {}
        for j in self.layer.spec.get("joins") or []:
            (ft, fc, _), (tt, tc, _) = parse_ref(j["from"]), parse_ref(j["to"])
            if not (j.get("many_to_one") or j.get("one_to_one")):
                self.notes.append(f"relationship {j['from']} -> {j['to']} not converted: many-to-many")
                continue
            if (ft, fc) not in self.field or (tt, tc) not in self.field:
                self.notes.append(f"relationship {j['from']} -> {j['to']} not converted: a side is not a dataset")
                continue
            fd, td = self.datasets[ft]["name"], self.datasets[tt]["name"]
            to_field = self.field[(tt, tc)].split(".", 1)[1]
            r = {"name": _unique(f"{fd}_{self.field[(ft, fc)].split('.', 1)[1]}_to_{td}", used),
                 "from": fd, "to": td, "from_columns": [self.field[(ft, fc)].split(".", 1)[1]],
                 "to_columns": [to_field]}
            if j.get("inactive"):
                r["nonportable_extensions"] = _ext({"active": False})
            self.relationships.append(r)
            if [to_field] not in keys.setdefault(tt, []):
                keys[tt].append([to_field])
        for table, ks in keys.items():  # the one side of each relationship is a key of its table
            self.datasets[table]["primary_key"] = ks[0]
            if len(ks) > 1:
                self.datasets[table]["unique_keys"] = ks[1:]

    # ------------------------------------------------------------ expressions

    def col(self, table: str, column: str) -> str:
        f = self.field.get((table, column))
        if not f:
            raise Skip(f"reads {table}[{column}], which is not a column of a converted table")
        return f

    def sql(self, text: str) -> tuple[str, set[str]]:
        """A captured expression with {T[C]} as dataset.field, and the datasets it reads."""
        reads: set[str] = set()

        def sub(m: re.Match) -> str:
            t = m.group(1)
            t = t[1:-1].replace("''", "'") if t.startswith("'") else t
            f = self.col(t, m.group(2))
            reads.add(f.split(".", 1)[0])
            return f
        return _COL.sub(sub, text), reads

    def name_of(self, key: str) -> str:
        if key not in self.metric_name:
            self.metric_name[key] = _unique(key.replace("__", "_part"), set(self.metric_name.values()))
        return self.metric_name[key]

    # ------------------------------------------------------------ metrics

    def convert_all(self) -> None:
        for p, d in (self.layer.spec.get("parameters") or {}).items():
            self.params[p] = _param(p, d)
        for key in self.layer.metrics:
            self.name_of(key)
        pending = list(self.layer.metrics)
        while pending:  # formulas convert once what they read has; a pass with no progress ends it
            progress, later = False, []
            for key in pending:
                try:
                    self.convert(key)
                    progress = True
                except _Wait:
                    later.append(key)
                except (Skip, LayerError) as e:
                    self.result[key] = {"skipped": str(e)}
                    progress = True
            if not progress:
                for key in later:
                    self.result[key] = {"skipped": "reads a metric in a cycle"}
                break
            pending = later

    def convert(self, key: str) -> None:
        m = self.layer.metrics[key]
        status = m.get("status", "captured" if m.get("hidden") else None)
        if status == "presentation":
            self.result[key] = {"value_of": m.get("value"), "why": m.get("why")}
            return
        if status != "captured":
            raise Skip(m.get("why") or f"status {status}")
        for shape, why in (("by_scope", "the answer depends on which column the question groups by (ISINSCOPE)"),
                           ("latest", "a latest-period VAR (T[C] = MAX(T[C]) - n)"),
                           ("iterate", "computed per value of a column, then combined (SUMX over a measure)")):
            if shape in m:
                raise Skip(why)
        name = self.metric_name[key]
        doc = {"name": name}
        if m.get("label") or m.get("hidden"):
            doc["description"] = m.get("label") or f"part of {m.get('of')}"
        if "rank" in m:
            return self.rank(key, m)
        if "formula" in m:
            try:
                self.compose(key, m, doc)
            except _Inline as e:
                self.result[key] = {"inlined": str(e), "why": "reads no metric; formulas that read it carry it"}
                return
        elif "agg" in m:
            self.leaf(key, m, doc)
        else:
            raise Skip("no aggregation, formula or rank")
        if m.get("dax"):
            doc["ai_context"] = {"instructions": f"Power BI measure {m.get('label') or key}: {m['dax']}"}
        name = f"{doc['_dataset']}.{name}" if "_dataset" in doc else name
        self.metrics[name] = doc
        self.result[key] = {"metric": name} | ({"hidden": True} if m.get("hidden") else {})

    def leaf(self, key: str, m: dict, doc: dict) -> None:
        home = self.datasets.get(m["table"])
        if not home:
            raise Skip(f"aggregates {m['table']}, which is not a converted table")
        expr, reads = self.sql(m["expr"]) if m.get("expr") not in (None, "*") else ("*", set())
        if reads - {home["name"]}:
            raise Skip("the aggregated expression reads another table (RELATED)")
        if m["agg"] == "selected":
            raise Skip("the value of a column in the question's cell: a parameter biontiq binds, not a metric")
        if m["agg"] not in _AGG:
            raise Skip(f"the aggregate {m['agg']}, which has no ontiq form")
        sql = _AGG[m["agg"]].format(expr)
        params: list[dict] = []
        conds = [self.sql(self.cell_values(f, params)) for f in m.get("filter") or []]
        own = [c for c, r in conds if not r - {home["name"]} and "PARAM(" not in c]
        other = [c for c, r in conds if r - {home["name"]} or "PARAM(" in c]  # a PARAM lives in a filter metric
        if own:
            sql += " FILTER (WHERE " + " AND ".join(own) + ")"
        if other:  # a condition on a dimension: an ONTIQ filter metric over the aggregate as a hidden base
            if m.get("time"):
                raise Skip("a period shift together with a filter on another table")
            filt = {"filter": {"base": self.base(key, home["name"], sql, expr == "*"), "where": " AND ".join(other)}}
            if params:
                filt["params"] = params
            doc["expression"] = {"sql": sql}  # ontiq's K1427 fix replaces it with the portable expansion
            if not m.get("context"):
                doc["nonportable_extensions"] = _ext(filt)
                return
            # and a removal: the level of detail of that filter metric (a named base)
            name = _unique(f"{self.metric_name[key]}_filtered", set(self.metric_name.values()) | set(self.metrics))
            self.metrics[name] = {"name": name, "description": f"{key} before its filter removal",
                                  "expression": {"sql": sql}, "nonportable_extensions": _ext(filt)}
            dims, keep = self.removed(m["context"])
            lod = {"lod": {"type": "exclude", "dimensions": dims, "base": name}}
            if params:  # declared where the query binds them too: ontiq binds requested metrics' own parameters
                lod["params"] = params
            doc["nonportable_extensions"] = _ext(lod)
            doc["_removal"] = {"keep": keep, "dimensions": dims}
            return
        doc["expression"] = {"sql": sql}
        if expr == "*":  # COUNTROWS: no column names the home, so the metric lives on its dataset,
            doc["_dataset"], doc["_qualified"] = home["name"], sql  # where it reads its own fields unqualified
            doc["expression"] = {"sql": _unqualify(sql, home["name"])}
        if m.get("time") and m.get("context"):
            raise Skip("a period shift and a filter removal on one metric")
        if m.get("time"):
            doc["nonportable_extensions"] = _ext({"window": self.window(m["time"])})
        elif m.get("context"):
            dims, keep = self.removed(m["context"])
            doc["nonportable_extensions"] = _ext({"lod": {"type": "exclude", "dimensions": dims}})
            doc["_removal"] = {"keep": keep, "dimensions": dims}

    def cell_values(self, f: str, params: list[dict]) -> str:
        """A captured filter's values computed per question, as ontiq parameters biontiq binds: the values of a
        list ({values:T[C]}, a set) and the account a cell holds (a `selected` part, one value, BLANK as 0).
        Any other value computed for the cell has no ontiq form."""
        def declare(name: str, kind: str, table: str, column: str, multiple: bool) -> str:
            typ = {"int64": "int", "double": "float", "decimal": "float"}.get(
                (self.layer.tables[table].get("columns") or {}).get(column, {}).get("type"), "string")
            zero = "" if typ == "string" else 0
            if name not in {p["name"] for p in params}:
                params.append({"name": name, "type": typ, **({"multiple": True} if multiple else {}),
                               "default": [zero] if multiple else zero})
            self.computed[name] = {"kind": kind, "table": table, "column": column}
            return f"(PARAM('{name}'))" if multiple else f"PARAM('{name}')"  # a set is the whole IN list

        def values(m: re.Match) -> str:
            t, c = _unquote(m.group(1)), m.group(2)
            return declare(f"list_{snake(t)}_{snake(c)}", "values", t, c, True)

        def picked(m: re.Match) -> str:
            part = self.layer.metrics.get(m.group(1)) or {}
            if part.get("agg") != "selected":
                raise Skip("compares rows with a value computed for the question's cell, which ontiq has no form for")
            t, c, _ = parse_ref(part["expr"].strip("{}"))
            return declare(f"selected_{snake(t)}_{snake(c)}", "selected", t, c, False)
        f = _VALUES.sub(values, f)
        f = re.sub(r"coalesce\(\{@([a-z0-9_]+)\}, (?:0|'')\)", picked, f)
        if "{@" in f:
            raise Skip("compares rows with a value computed for the question's cell, which ontiq has no form for")
        return f

    def base(self, key: str, home: str, sql: str, rows: bool) -> str:
        """The hidden plain metric a filter metric filters; one per distinct aggregate."""
        if sql not in self.bases:
            name = _unique(f"{self.metric_name[key]}_base", set(self.metric_name.values()) | set(self.metrics))
            doc = {"name": name, "description": f"the aggregate {key} filters", "expression": {"sql": sql}}
            if rows:  # COUNT(*) has no column naming its home: dataset-scoped, as for COUNTROWS
                doc |= {"_dataset": home, "_qualified": sql, "expression": {"sql": _unqualify(sql, home)}}
                name = f"{home}.{name}"
            self.metrics[name] = doc
            self.bases[sql] = name
        return self.bases[sql]

    def window(self, t: dict) -> dict:
        if t.get("to_date"):
            if t["to_date"] not in ("year", "quarter", "month"):
                raise Skip(f"to-date over {t['to_date']}")
            return {"type": "cumulative", "reset": t["to_date"]}
        shift, unit = t.get("shift"), t.get("unit")
        if not isinstance(shift, int) or shift >= 0 or unit not in _UNITS:
            raise Skip(f"a period shift of {shift} {unit} (only earlier periods convert)")
        return {"type": "offset", "periods": -shift, "unit": unit, "calculation": "value"}

    def removed(self, context: list[dict]) -> tuple[list[str], str]:
        """The fields a removal excludes, and what it keeps of the question's filters on them: `none` (ALL,
        REMOVEFILTERS: the filters go too) or `filters` (ALLSELECTED: only the grouping goes). Both are an
        exclude level of detail; biontiq sends a filter on such a field so that ontiq applies it or not."""
        dims: list[str] = []
        keeps = {c.get("keep", "none") for c in context}
        if len(keeps) > 1:
            raise Skip("removes some filters as ALL does and others as ALLSELECTED does, on one metric")
        for c in context:
            if c.get("level"):
                raise Skip(f"removes the {c['level']} level of a date (ALL('Calendar'[Date].[{c['level'].title()}]))")
            if c.get("except"):
                raise Skip("removes the filters on all but some columns (ALLEXCEPT)")
            target = c["remove"]
            if "[" in target:
                t, col, _ = parse_ref(target)
                dims.append(self.col(t, col))
            else:  # a whole table: DAX's expanded table, every column its rows reach
                t = target.strip().strip("'")
                for rt in self.layer.reachable(t):
                    dims += [f"{self.datasets[rt]['name']}.{f['name']}" for f in self.datasets.get(rt, {}).get("fields", [])]
        return sorted(set(dims)), keeps.pop()

    def compose(self, key: str, m: dict, doc: dict) -> None:
        members, params = [], []

        def sub(x: re.Match) -> str:
            if x.group(1):
                p = x.group(1)
                if p not in self.params:
                    raise Skip(f"reads the what-if parameter {p}, which the capture does not declare")
                params.append(p)
                return f"PARAM('{p}')"
            k = x.group(2)
            if k not in self.layer.metrics:
                raise Skip(f"reads {k}, which is not a captured metric")
            if k not in self.result:
                raise _Wait()
            got = self.result[k]
            if k in self.inline:
                params.extend(self.inline[k][1])
                return f"({self.inline[k][0]})"
            if "metric" not in got or "variation" in got:
                raise Skip(f"reads {k}, which is not converted" + ("" if got.get("skipped") else " (a rank or display measure)"))
            members.append(got["metric"])
            return got["metric"]
        if "{@" in m["formula"]:
            raise Skip("a filter compared with the value of a metric in the question's cell")
        expr = _REF.sub(sub, m["formula"])
        if not members:  # a what-if value alone: inlined where a formula reads it
            self.inline[key] = (expr, params)
            raise _Inline(expr)
        lead = self.metrics[members[0]]
        first = lead.get("_qualified") or lead["expression"]["sql"]
        doc["expression"] = {"sql": first}  # ontiq's K1427 fix replaces it with the portable expansion
        data: dict = {"compose": {"expr": expr, "fill": 0}}  # DAX: BLANK is 0 in arithmetic (BLANK + 5 = 5)
        if self.powerbi:  # a member that cannot reach a column asked by repeats its value, as Power BI shows it
            data["compose"]["unreachable"] = "repeat"
        if params:
            data["params"] = [self.params[p] for p in dict.fromkeys(params)]
        doc["nonportable_extensions"] = _ext(data)

    def rank(self, key: str, m: dict) -> None:
        r = m["rank"]
        base = self.result.get(r["of"])
        if base is None:
            raise _Wait()
        if "metric" not in base:
            raise Skip(f"ranks {r['of']}, which is not converted")
        t, c, _ = parse_ref(r["over"])
        over = self.col(t, c)
        fn = "dense_rank" if r.get("ties") == "dense" else "rank"
        name = f"{fn}_{over.replace('.', '_')}" + ("_asc" if r.get("order") == "asc" else "")
        step = {"function": fn, "over": [over]} | ({"order": "asc"} if r.get("order") == "asc" else {})
        self.variations[name] = {"name": name, "steps": [{"rank": step}]}
        self.result[key] = {"metric": base["metric"], "variation": name} | ({"hidden": True} if m.get("hidden") else {})

    # ------------------------------------------------------------ output

    def drop(self, names: set[str], why: str) -> None:
        """Removes ontiq metrics, and every compose or rank that reads them."""
        while names:
            for n in names:
                self.metrics.pop(n, None)
            for key, r in self.result.items():
                if r.get("metric") in names:
                    self.result[key] = {"skipped": why}
            gone = set()
            for n, d in self.metrics.items():
                comp, filt, lod = _payload(d).get("compose"), _payload(d).get("filter"), _payload(d).get("lod") or {}
                if comp and set(re.findall(r"[a-z0-9_.]+", comp["expr"])) & names or filt and filt["base"] in names \
                        or lod.get("base") in names:
                    gone.add(n)
            why = "reads a metric ontiq refused"
            names = gone

    def document(self) -> dict:
        datasets = [dict(d) for d in self.datasets.values()]
        for d in datasets:
            own = [{k: v for k, v in m.items() if not k.startswith("_")} for m in self.metrics.values()
                   if m.get("_dataset") == d["name"]]
            if own:
                d["metrics"] = own
        doc = {"version": "0.3.0.dev0", "name": snake(self.layer.model),
               "description": f"Power BI model {self.layer.model}, from its capture",
               "datasets": datasets, "relationships": self.relationships,
               "metrics": [{k: v for k, v in m.items() if not k.startswith("_")}
                           for m in self.metrics.values() if "_dataset" not in m]}
        model: dict = {}
        if self.variations:
            model["variations"] = list(self.variations.values())
        if self.powerbi and any("window" in _payload(m) for m in self.metrics.values()):
            model["window_cells"] = "calendar"  # a window's periods from the calendar, as Power BI's visuals show
        if model:
            doc["nonportable_extensions"] = _ext(model)
        return doc

    def conversion(self, ossie: str, portable: str, connect: dict) -> dict:
        return {"model": self.layer.model, "ossie": ossie, "portable": portable, "connect": connect,
                "powerbi_semantics": self.powerbi,
                "metrics": {k: self.result.get(k, {"skipped": "not reached"}) for k in self.layer.metrics},
                "fields": {f"{t}[{c}]": f for (t, c), f in self.field.items()},
                "parameters": {p: {"default_assumed": (self.layer.spec["parameters"][p].get("default") is None)} | d
                               for p, d in self.params.items()},
                "removals": {n: d["_removal"] for n, d in self.metrics.items() if "_removal" in d},
                "computed": self.computed,
                "notes": self.notes}


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data) -> bool:  # ontiq refuses YAML anchors
        return True


def _dump(doc: dict) -> str:
    return yaml.dump(doc, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=120)


class _Inline(Exception):
    """A formula that reads no metric (a what-if value alone): ontiq composes need a metric."""


class _Wait(Exception):
    """A formula or rank reads a metric not converted yet."""


def _unique(name: str, used: set[str]) -> str:
    name = name if re.match(r"[a-z_]", name) else f"x_{name}"
    out, i = name, 2
    while out in used:
        out, i = f"{name}_{i}", i + 1
    used.add(out)
    return out


def _unquote(t: str) -> str:
    return t[1:-1].replace("''", "'") if t.startswith("'") else t


def _unqualify(sql: str, dataset: str) -> str:
    return re.sub(rf"\b{dataset}\.([a-z0-9_]+)", r"\1", sql)


def _quote(column: str) -> str:
    return column if re.fullmatch(r"[a-z_][a-z0-9_]*", column) else '"' + column.replace('"', '""') + '"'


def _param(name: str, d: dict) -> dict:
    nums = [d.get(x) for x in ("min", "max", "step", "default") if d.get(x) is not None] + list(d.get("choices") or [])
    if any(isinstance(v, str) for v in nums):  # a slicer over a text column (an Allowed/Paid toggle)
        typ = "string"
    else:
        typ = "int" if all(isinstance(v, int) and not isinstance(v, bool) for v in nums) else "float"
    p = {"name": snake(name), "type": typ}
    if d.get("choices"):
        p["allowed"] = d["choices"]
    else:
        p |= {k: d[k] for k in ("min", "max") if d.get(k) is not None}
    # Power BI's slicer may have no default; ontiq needs one to load. It is a placeholder (conversion.yaml flags it
    # default_assumed) that never computes a number: biontiq refuses a question that does not bind it.
    if d.get("default") is not None:
        p["default"] = d["default"]
    else:
        p["default"] = d["choices"][0] if "allowed" in p else d["min"] if d.get("min") is not None else 0
    return p


# ------------------------------------------------------------------ checking with ontiq

def _ontiq_bin(given: str | None) -> str | None:
    return given or os.environ.get("ONTIQ_BIN")


def _refusals(binary: str, model: Path, names: list[str], fixes: dict[str, str] | None = None) -> dict[str, str]:
    """ontiq's refusals: the load's errors by metric, then each metric planned once (its dimensions).
    A K1427 that carries the expected portable expression goes to `fixes` (metric -> SQL), not a refusal."""
    out = subprocess.run([binary, "validate", str(model)], capture_output=True, text=True, check=False)
    env = json.loads(out.stdout or "{}")
    doc = yaml.safe_load(model.read_text(encoding="utf-8"))
    bad: dict[str, str] = {}
    for d in env.get("diagnostics", []):
        if d.get("severity") != "error":
            continue
        ptr = (d.get("pointer") or "").split("/")
        if len(ptr) > 2 and ptr[1] == "metrics" and ptr[2].isdigit():
            if d["code"] == "K1427" and fixes is not None and (d.get("fix") or {}).get("value"):
                fixes[doc["metrics"][int(ptr[2])]["name"]] = d["fix"]["value"]
                continue
            bad.setdefault(doc["metrics"][int(ptr[2])]["name"], f"ontiq {d['code']}: {d['message']}")
        elif len(ptr) > 4 and ptr[1] == "datasets" and ptr[3] == "metrics" and ptr[4].isdigit():
            ds = doc["datasets"][int(ptr[2])]
            bad.setdefault(f"{ds['name']}.{ds['metrics'][int(ptr[4])]['name']}", f"ontiq {d['code']}: {d['message']}")
        else:
            raise RuntimeError(f"ontiq refuses the model outside its metrics: {d['code']} {d.get('pointer')}: "
                               f"{d['message']}")
    if bad or fixes:
        return bad
    lines = "".join(json.dumps({"command": "dimensions", "metric": n}) + "\n" for n in names)
    out = subprocess.run([binary, "serve", "--stdio", "--model", str(model), "--platform", "duckdb"],
                         input=lines, capture_output=True, text=True, check=False)
    for n, line in zip(names, out.stdout.splitlines()):
        env = json.loads(line)
        if not env.get("ok"):
            d = next((x for x in env["diagnostics"] if x.get("severity") == "error"), env["diagnostics"][0])
            bad[n] = f"ontiq {d['code']}: {d['message']}"
    return bad


# ------------------------------------------------------------------ entry points

def portable(doc: dict) -> dict:
    """The model without ontiq's extensions: what any Ossie reader understands. Metrics that need an
    extension are left out, and so are inactive relationships (without the flag they would be active)."""
    def plain(x: dict) -> bool:
        return "nonportable_extensions" not in x

    out = {k: v for k, v in doc.items() if k not in ("nonportable_extensions", "datasets", "relationships", "metrics")}
    out["datasets"] = []
    for d in doc["datasets"]:
        d = dict(d)
        if "metrics" in d:
            d["metrics"] = [m for m in d["metrics"] if plain(m)] or None
            if d["metrics"] is None:
                del d["metrics"]
        out["datasets"].append(d)
    out["relationships"] = [r for r in doc["relationships"] if plain(r)]
    out["metrics"] = [m for m in doc["metrics"] if plain(m)]
    return out


def connect(layer: BILayer, folder: Path | None, model: str) -> dict:
    """How ontiq reaches the data: the stand-in DuckDB beside the capture (an import's, or `bisynth`'s),
    and the Databricks catalog and schema the tables are assumed in."""
    wh = layer.spec.get("warehouse") or {}
    out: dict = {}
    db = folder / "pilot.duckdb" if folder else None
    if db and db.exists():
        out["duckdb"] = {"db": str(db.resolve()),
                         "serve": f"ontiq serve --stdio --model {model} --db {db.resolve()}"}
    out["databricks"] = {"catalog": wh.get("catalog"), "schema": wh.get("schema"),
                         "serve": f"ontiq serve --stdio --model {model} --databricks <profile> --warehouse <id>"}
    return out


def export(layer: BILayer, out: str | Path, ontiq: str | None = None, capture: str | Path | None = None,
           powerbi: bool = True) -> list[Path]:
    """Writes <model>.ontiq.yaml, <model>.ossie.yaml and conversion.yaml; returns their paths in that
    order. `capture` is the capture folder, where a stand-in pilot.duckdb may be."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    m = _Model(layer, powerbi)
    m.add_datasets()
    m.add_relationships()
    m.convert_all()
    name = snake(layer.model)
    path, plain = out / f"{name}.ontiq.yaml", out / f"{name}.ossie.yaml"
    head = (f"# Generated from the capture of Power BI model {layer.model} by insurance_context.biossie;\n"
            "# edit the capture, not this file. How to ask it: conversion.yaml.\n")
    binary = _ontiq_bin(ontiq)
    for _ in range(100):
        path.write_text(head + "# Ossie with ontiq's ONTIQ extensions: the model ontiq serves.\n"
                        + _dump(m.document()), encoding="utf-8")
        if not binary:
            break
        fixes: dict[str, str] = {}
        bad = _refusals(binary, path, list(m.metrics), fixes)
        if not bad and not fixes:
            break
        for n, sql in fixes.items():  # the engine's own expansion of a compose or filter metric
            m.metrics[n]["expression"] = {"sql": sql}
        for n, why in bad.items():
            m.drop({n}, why)
    plain.write_text(head + "# Portable Ossie: the extended model less what needs ONTIQ extensions.\n"
                     + _dump(portable(m.document())), encoding="utf-8")
    if binary and (bad := _refusals(binary, plain, [])):  # the portable part must load on its own
        raise RuntimeError(f"ontiq refuses the portable model: {bad}")
    conv = out / "conversion.yaml"
    conv.write_text("# How each captured Power BI metric is asked of ontiq: metric, metric + variation,\n"
                    "# value_of (a display measure), or skipped with the reason.\n"
                    + _dump(m.conversion(path.name, plain.name,
                                         connect(layer, Path(capture) if capture else None, path.name))),
                    encoding="utf-8")
    return [path, plain, conv]


def parity(layer: BILayer, conv: dict, model: Path, db: Path, dims: list[str], params: dict,
           binary: str) -> dict:
    """Every converted metric, alone and by each dimension (`Table[Column]` or `Table[Column]:grain`),
    from ontiq on `db` and from the capture's own compiler on the same file. Returns counts (`match`,
    `mismatch`, `both_refuse`, `only_ontiq_refuses`, `only_layer_refuses`) and `problems`. A missing
    number is 0 on both sides (BLANK), and a month key compares on its first 7 characters."""
    from decimal import Decimal

    import duckdb

    def num(v):
        return 0.0 if v is None else float(Decimal(str(v)))

    def key(v):
        s = None if v is None else str(v)
        return s[:7] if s and len(s) >= 7 and s[4] == "-" else s

    from .biontiq import _declared_params

    declares = _declared_params(yaml.safe_load(Path(model).read_text(encoding="utf-8")))
    names = {p: (conv.get("parameters") or {}).get(p, {}).get("name", p) for p in params}
    asks = [(k, r["metric"], d) for k, r in conv["metrics"].items()
            if "metric" in r and not r.get("hidden") and "variation" not in r for d in [None, *dims]]
    proc = subprocess.Popen([binary, "serve", "--stdio", "--model", str(model), "--db", str(db)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(req: dict) -> dict:
        proc.stdin.write(json.dumps({"command": "run", "request": req}) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    con = duckdb.connect(str(db), read_only=True)
    out = dict.fromkeys(("match", "mismatch", "both_refuse", "only_ontiq_refuses", "only_layer_refuses"), 0)
    problems = []
    try:
        for k, name, d in asks:
            dim = []
            if d:
                t, c, g = parse_ref(d)
                f = conv["fields"][f"{t}[{c}]"]
                dim = [{"field": f, "grain": g} if g else f]
            req = {"metrics": [name], "dimensions": dim}
            bound = {names[p]: v for p, v in params.items() if names[p] in declares.get(name, set())}
            env = ask(req | ({"ontiq": {"params": bound}} if bound else {}))
            try:
                want = {key(r[0]) if d else None: num(r[-1])
                        for r in con.execute(layer.compile([k], by=[d] if d else [], params=params)).fetchall()}
                lerr = None
            except Exception as e:  # noqa: BLE001 - any refusal of the compiler or the database
                want, lerr = None, f"{type(e).__name__}: {str(e)[:160]}"
            if not env["ok"]:
                diag = next((x for x in env["diagnostics"] if x.get("severity") == "error"), env["diagnostics"][0])
                out["both_refuse" if lerr else "only_ontiq_refuses"] += 1
                if not lerr:
                    problems.append((k, d, f"ontiq {diag['code']}: {diag['message'][:160]}"))
                continue
            if lerr:
                out["only_layer_refuses"] += 1
                problems.append((k, d, f"layer {lerr}"))
                continue
            got = {key(r[0]) if d else None: num(r[-1]) for r in env["result"]["rows"]}
            bad = [c for c in set(got) | set(want)
                   if abs(got.get(c, 0.0) - want.get(c, 0.0)) > 1e-9 * max(1.0, abs(want.get(c, 0.0)))]
            if bad:
                c = min(bad, key=str)
                out["mismatch"] += 1
                problems.append((k, d, f"{len(bad)} cells differ, e.g. {c}: ontiq {got.get(c)}, layer {want.get(c)}"))
            else:
                out["match"] += 1
    finally:
        proc.stdin.close()
        proc.wait()
        con.close()
    return out | {"problems": problems}


def summary(conv: dict) -> str:
    shown = {k: v for k, v in conv["metrics"].items() if not v.get("hidden")}
    n = lambda f: sum(1 for v in shown.values() if f(v))  # noqa: E731
    return (f"{conv['model']}: {n(lambda v: 'metric' in v and 'variation' not in v)} metrics, "
            f"{n(lambda v: 'variation' in v)} as variations, {n(lambda v: 'value_of' in v)} display measures, "
            f"{n(lambda v: 'skipped' in v)} not converted (hidden parts excluded)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m insurance_context.biossie", description=__doc__.split("\n")[0])
    ap.add_argument("capture", help="a folder with capture.yaml (ictx pbi import --out)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ontiq", help="the ontiq binary, to validate and plan every metric (or ONTIQ_BIN)")
    ap.add_argument("--no-powerbi-semantics", dest="powerbi", action="store_false",
                    help="ontiq's own behaviour where it differs from Power BI (a formula part that cannot reach a "
                         "column refuses; a window shows only periods with rows), instead of Power BI's")
    ap.add_argument("--check", nargs="*", metavar="DIM",
                    help="then compare every metric, alone and by each Table[Column][:grain], with the capture's "
                         "compiler on the capture's pilot.duckdb (needs ontiq)")
    ap.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                    help="a what-if value for --check (default: each parameter's ontiq default)")
    a = ap.parse_args(argv)
    layer = BILayer.load(a.capture)
    files = export(layer, a.out, a.ontiq, capture=a.capture, powerbi=a.powerbi)
    conv = yaml.safe_load(files[2].read_text(encoding="utf-8"))
    print(summary(conv))
    for f in files:
        print(f"  {f}")
    if a.check is None:
        return 0
    binary, db = _ontiq_bin(a.ontiq), Path(a.capture) / "pilot.duckdb"
    if not binary or not db.exists():
        print("--check needs ontiq (--ontiq or ONTIQ_BIN) and the capture's pilot.duckdb (bisynth makes one)")
        return 2
    params = {p: d["default"] for p, d in conv["parameters"].items()}
    for kv in a.param:
        p, _, v = kv.partition("=")
        params[p] = json.loads(v) if re.fullmatch(r"-?\d+(\.\d+)?", v) else v
    res = parity(layer, conv, files[0], db, a.check, params, binary)
    problems = res.pop("problems")
    print("check:", ", ".join(f"{k} {v}" for k, v in res.items()))
    for k, d, why in problems:
        print(f"  {k} by {d or '(total)'}: {why}")
    return 1 if res["mismatch"] or res["only_ontiq_refuses"] or res["only_layer_refuses"] else 0


if __name__ == "__main__":
    sys.exit(main())
