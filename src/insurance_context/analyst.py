"""The analyst: one loop, the way Claude Code works. The model reads the question, calls a few plain tools, sees what
they return, and answers. Code never guesses what a question means: it looks things up, runs what the model asks for
under the owner's scope, and says exactly what it ran. Spec: docs/powerbi/ANALYST_SPEC.md.

    tools, prompt, wrap = install(kit, folder)    # as desk_harness.install, so the server is unchanged
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import functools
import json
import os
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import TypedDict

import yaml

from . import bi_agent as bi
from . import findable, insurance
from .telemetry import info, logger, mark, span, text_allowed
from .agent_runtime import RunContext

MAX_CALLS = 8        # tool calls one question may make
TURN_SECONDS = 120   # and the time it may take, before it answers from what it has
ROWS = 30            # rows of one result the model reads
AT_ONCE = 5          # steps on the warehouse together
EXPLAIN_SECONDS = 60
SPLITS = 6           # columns one layer of explain splits by
VALUES = 30          # a column with at most this many values has them listed in the prompt
COLUMNS = 40         # columns listed with their values
ENOUGH = "Answer now from what you have: this question has had its tool calls."
_SKIP = re.compile(r"(?i)(^id$|id$|key$|image|sort|colou?r|url|latitude|longitude|guid|flag)")

TURN = contextvars.ContextVar("analyst_turn", default=None)

METHOD = """You are a health-plan analyst. You answer business questions from the governed Power BI measures listed below, with
numbers from the warehouse. Never state a number you did not compute.

How to work:
- Plan every number the answer needs, then call compute once with all of them as steps; they run together. Each step is
  {"metrics": [keys], "by": [columns], "filters": {column: value or [values]}, "top": n, "order_by": key, "ascending": bool}.
  Use the keys as listed (total_pmpm, not base:total_pmpm), and columns as Table[Column]; a date column takes a grain,
  Calendar[Date]:month. Mark "show": true on the one step whose rows your answer is about: that is the chart beside it.
  The shown step holds the measure asked about and measures in its unit only (PMPMs with PMPMs, not counts or rates
  per 1,000); put the others in steps of their own.
- A question with no period means the latest month with data (below). Comparing periods is a list of values with the
  date column in `by`, e.g. by ["Calendar[Date]:month"], filters {"Calendar[Date]:month": ["2025-09", "2026-09"]}.
- "Highest", "where", "which": compute `by` that column with order_by, every value, and name the first.
- "Why is X the highest": compare X with everyone in the same period, the measure and its parts, both in one compute.
- "Why did it change" or "what drove it": compute the measure and its parts for the two periods, then call explain once
  for the measure to find which slice carried the change. One layer; offer the next.
- A result marked empty has no number under its scope: say so, never report it as zero, and say what the result says
  empties it (a part of the owner's scope, or the measure itself), in the owner's words.
- Only the owner's scope is applied for you, and each result says it. Never add a filter on a scope column.
- A result's footnotes are on screen under its chart. Mention one only when it changes what a number means (a what-if
  value assumed, synthetic data, a value repeated across a grouping), in a few plain words.

How to answer: two to four sentences for the actuarial and medical-economics team, in payer terms (PMPM, member
months, utilization per 1,000, unit cost, ALOS, MLR, risk-adjusted PMPM, trend, mix). Lead with the metric, the cell
and the period the results show, at their grain ("<Month> <year>" for a month, "Q3 <year>" for a quarter, the year
alone for a year: never a month for a yearly figure). Call a measure by its name in quotes in the catalog and in the
results ("Medical PMPM, net paid"), never by its key or a Power BI field name with underscores. Quantify a change in absolute and percent terms, and attribute it to
utilization, unit cost or mix when the drivers are given. Use only figures in the results; never state a share,
significance, cause, seasonality or claims completion the results do not give. Figures with units: PMPM to two
decimals, percents to one. No filler or editorializing, and no reference to the chart, the table or what is shown.
Never say how the numbers were found: no tools (compute, explain), steps, keys or SQL. End with one offer of the
analytic next step, beginning "Would you like": "Would you like the utilization and unit-cost split of inpatient
PMPM in Illinois?". A reply such as "sure" takes it.

"""


class Step(TypedDict, total=False):
    metrics: list[str]
    by: list[str]
    filters: dict[str, str | int | float | list[str | int | float]]
    top: int
    order_by: str
    ascending: bool
    params: dict[str, str | int | float]
    show: bool


def last_compute(steps: list[tuple[str, dict]]) -> list[dict]:
    """The steps of the planner's last compute call: a first try it corrected (a column mistyped, a value refused) is
    not what it answered from."""
    calls = [given.get("steps", []) for name, given in steps if name == "compute" and given.get("steps")]
    return calls[-1] if calls else []


class Analyst:
    def __init__(self, kit, folder=None):
        self.kit, self.layer = kit, kit.layer
        self.folder = Path(folder or kit.folder)
        self.catalog = findable.load(self.folder, self.layer.captured())
        p = self.folder / "analysis_default.yaml"
        self._scope_said = ((yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("filters") or {}) if p.exists() else {}
        conf = self.folder / "precedents.yaml"
        self.drivers = ((yaml.safe_load(conf.read_text(encoding="utf-8")) or {}).get("drivers") or []) if conf.exists() else []
        self._scope: dict | None = None
        self._values: dict[str, list] = {}
        self._latest: str | None = None
        self._latest_by: dict[str, str | None] = {}  # another date column -> its latest month (latest_for)
        self._others: dict[str, list[str]] = {}  # another date column -> the measures that reach only it
        self._ready = threading.Event()
        self._lock = threading.Lock()
        threading.Thread(target=self._warm, daemon=True).start()

    # -- what is read once ------------------------------------------------------------------------------------------

    def scope(self) -> dict:
        """The owner's scope, with "latest" read once: the last value at which the headline measure has a number under
        the rest of the scope. A period table runs past the data, so its last value alone can be a month with nothing."""
        if self._scope is None:
            fixed = {c: v for c, v in self._scope_said.items() if str(v).lower() != "latest"}
            out = dict(self._scope_said)
            for col in [c for c, v in self._scope_said.items() if str(v).lower() == "latest"]:
                try:
                    out[col] = self._latest_of(col, fixed)
                except Exception as exc:  # noqa: BLE001 - said in the log; the value stays as written
                    LOG.warning(f"scope {col}: latest not read ({exc})")
            self._scope = out
        return self._scope

    def _latest_of(self, col: str, fixed: dict):
        last = lambda vs: max(vs, key=lambda x: (_num(x) is not None, _num(x) or 0, str(x)))  # noqa: E731 - 37529 after 9999
        if k := self.headline():
            try:
                reach = {c.split(":")[0] for c in self.layer.columns_for(k)}
                rest = {c: v for c, v in fixed.items() if c.split(":")[0] in reach}
                for where in ([rest, {}] if rest else [{}]):  # under the rest of the scope, else the data's own last
                    have = [r[0] for r in self.kit.measure(k, [col], self.kit.resolve(where)[0],
                                                           limit=bi.MAX_VALUES + 1)[1]
                            if r[0] is not None and r[-1] not in (None, 0)]
                    if have:
                        return last(have)
            except Exception as exc:  # noqa: BLE001 - then the column's own last value, under its table's scope
                LOG.warning(f"scope {col}: no value with {k[0]} ({str(exc)[:140]})")
        table = col.split("[")[0]
        same = {c: v for c, v in fixed.items() if c.split("[")[0] == table}
        held = [r[0] for r in self.kit.wh.query(self.kit._values_sql(col, self.kit.resolve(same)[0]), bi.MAX_VALUES + 1)[1]
                if r[0] is not None]
        return last(held) if held else "latest"

    def scope_for(self, metrics: list[str]) -> dict:
        """The part of the owner's scope these measures reach."""
        try:
            reach = {c.split(":")[0] for c in self.layer.columns_for(metrics)}
        except Exception:  # noqa: BLE001
            return {}
        return {c: v for c, v in self.scope().items() if c.split(":")[0] in reach}

    def date_column(self) -> str | None:
        cols = [c for k in self.headline() for c in self.layer.columns_for([k]) if self.kit._type(c) == "dateTime"]
        cols.sort(key=lambda c: (not re.search(r"calendar|date", c.split("[")[0], re.IGNORECASE), c))
        return cols[0] if cols else None

    def date_for(self, metrics: list[str]) -> str | None:
        """The date column these measures reach: the model's own (date_column) when they reach it, else theirs. A
        snapshot fact (claimants as of a year-end anchor) reaches only its own date table."""
        main = self.date_column()
        try:
            cols = [c for c in self.layer.columns_for(metrics) if self.kit._type(c) == "dateTime"]
        except Exception:  # noqa: BLE001 - a measure that reaches no table: the model's own, and the engine says why
            return main
        if not cols or main in cols:
            return main
        cols.sort(key=lambda c: (not re.search(r"calendar|date", c.split("[")[0], re.IGNORECASE), c))
        return cols[0]

    def latest_for(self, col: str | None, metrics: list[str]) -> str | None:
        """The latest month with data on a date column: the model's own read at start, another's read once, by the
        measure asked about, and kept."""
        if not col:
            return None
        if col == self.date_column() and self._latest:
            return self._latest
        if col not in self._latest_by or self._latest_by[col] is None:  # not read yet (the warm-up still running)
            try:
                have = [str(r[0])[:7] for r in self.kit.measure(metrics[:1], [f"{col}:month"],
                                                                self.kit.resolve(self.scope_for(metrics[:1]))[0], limit=5000)[1]
                        if r[-1] is not None]
                self._latest_by[col] = max(have) if have else None
            except Exception as exc:  # noqa: BLE001
                LOG.warning(f"latest month on {col}: {type(exc).__name__}: {exc}")
                self._latest_by[col] = None
        return self._latest_by[col]

    def other_dates(self) -> dict[str, list[str]]:
        """Date columns other than the model's own, each with the measures that reach it and not the model's."""
        main, out = self.date_column(), {}
        for k in self.layer.captured():
            if (col := self.date_for([k])) and col != main:
                out.setdefault(col, []).append(k)
        return out

    def heads(self) -> list[tuple[str, dict]]:
        """The PMPMs that break into parts, the broadest first (most parts, then the shortest key): medical PMPM, made
        of inpatient, outpatient and professional, before a channel of pharmacy."""
        if getattr(self, "_heads", None) is None:
            got = [(k, p) for k in self.layer.captured()
                   if (p := insurance.plan(self.catalog, k)) and p["head"]["pmpm"] == k]
            self._heads = sorted(got, key=lambda kp: (-len(kp[1]["parts"]), len(kp[0]), kp[0]))
        return self._heads

    def headline(self) -> list[str]:
        """The model's main measure: the broadest PMPM with parts, else a total PMPM, else any."""
        if heads := self.heads():
            return [heads[0][0]]
        keys = [k for k in self.layer.captured() if re.search(r"pmpm", k)] or list(self.layer.captured())
        return sorted(keys, key=lambda k: ("total" not in k, k))[:1]

    def _warm(self) -> None:
        """The columns' values and the latest month with data, read once, ahead of the first question."""
        try:
            self.scope()
            counts: dict[str, int] = {}
            for k in self.layer.captured():
                try:
                    for c in self.layer.columns_for([k]):
                        if self.kit._type(c) == "string" and not _SKIP.search(c.split("[")[-1].rstrip("]")):
                            counts[c] = counts.get(c, 0) + 1
                except Exception:  # noqa: BLE001, S112 - a measure that reaches no table adds no column
                    continue
            cols = sorted(counts, key=lambda c: -counts[c])[:COLUMNS]

            def held(c):
                try:
                    return c, [r[0] for r in self.kit.wh.query(self.kit._values_sql(c), VALUES + 1)[1]]
                except Exception:  # noqa: BLE001
                    return c, None
            with ThreadPoolExecutor(AT_ONCE) as pool:
                self._values = {c: v for c, v in pool.map(held, cols) if v is not None}
            if (col := self.date_column()) and (k := self.headline()):
                have = [str(r[0])[:7] for r in self.kit.measure(k, [f"{col}:month"],
                                                                self.kit.resolve(self.scope_for(k))[0], limit=5000)[1]
                        if r[-1] is not None]
                self._latest = max(have) if have else None
            self._others = self.other_dates()
        except Exception as exc:  # noqa: BLE001 - the prompt then says less; questions still run
            LOG.warning(f"warming: {type(exc).__name__}: {exc}")
        finally:
            self._ready.set()

    # -- the prompt -------------------------------------------------------------------------------------------------

    def catalog_text(self) -> str:
        lines = ["Measures (role:key \"label\"; a measure's versions on one line):", self.catalog.context()]
        parts = []
        for k, p in self.heads():
            bits = [f"{x['pmpm']}" + (f" ({x['util']} × {x['cost']})" if x.get("util") and x.get("cost") else "")
                    for x in p["parts"]]
            parts.append(f"- {k} breaks into {' + '.join(bits)}")
        if parts:
            lines += ["", "Parts of each PMPM (by service category; utilization × unit cost):", *parts]
        return "\n".join(lines)

    def labels(self) -> dict[str, str]:
        """Measure key -> its Power BI label."""
        from .binames import name_of
        return {k: name_of(m, k) for k, m in self.layer.metrics.items()}

    def facts(self) -> str:
        """This turn's facts: what the owner's scope applies, the latest month with data, today."""
        self._ready.wait(timeout=30)
        cols = [f"- {c}: {', '.join(map(str, v[:VALUES]))}" if len(v) <= VALUES else f"- {c} (more than {VALUES} values)"
                for c, v in self._values.items()]
        out = ["Columns to cut by, with their values:", *cols]
        if col := self.date_column():
            out.append(f"Date column: {col} (grains :year :quarter :month)")
        if self._latest:
            out.append(f"Latest month with data: {self._latest}")
        for col, keys in (self._others or {}).items():
            out.append(f"Measures that do not reach {self.date_column()} use {col} instead (same grains), e.g. "
                       + ", ".join(keys[:6]) + (f" and {len(keys) - 6} more" if len(keys) > 6 else ""))
        if self.scope():
            out.append("Owner's scope, applied to every number for you (never add these): "
                       + "; ".join(f"{c} = {v}" for c, v in self.scope().items()))
        out.append(f"Today: {date.today().isoformat()}")
        return "\n".join(out)

    def prompt(self) -> str:
        return METHOD + insurance.PRIMER + "\n" + insurance.SAY + "\n\n" + self.catalog_text()

    # -- the tools --------------------------------------------------------------------------------------------------

    def compute(self, steps: list[dict]) -> str:
        """Every step under the owner's scope, together; the result each one keeps, in order, the shown one last."""
        if not steps:
            return "refused: no steps. Send each number the answer needs as a step."
        t = TURN.get() or {}
        first = t.get("n", 0) + 1
        t["n"] = first + len(steps) - 1
        with ThreadPoolExecutor(AT_ONCE) as pool:
            # each step runs in a copy of the caller's context (its span, whose conversation it is), taken here: a copy
            # taken in the worker would be the worker's own, empty one
            ctxs = [contextvars.copy_context() for _ in steps]
            done = list(pool.map(lambda cs: cs[0].run(self._one, cs[1]), zip(ctxs, steps)))
        shown = [i for i, s in enumerate(steps) if s.get("show")] or [len(steps) - 1]
        with self._lock:
            for i in [i for i in range(len(done)) if i not in shown] + shown:  # the page draws the last kept
                if done[i][1] is not None:
                    self.kit._keep(done[i][1])
        return "\n\n".join(f"R{first + i} {text}" for i, (text, _) in enumerate(done))

    def fetch(self, steps: list[dict]) -> list[dict | None]:
        """Each step's record, under the owner's scope, together; not kept for the page (the answer card's rows)."""
        with ThreadPoolExecutor(AT_ONCE) as pool:
            ctxs = [contextvars.copy_context() for _ in steps]
            return [rec for _, rec in pool.map(lambda cs: cs[0].run(self._one, cs[1]), zip(ctxs, steps))]

    def _one(self, step: dict) -> tuple[str, dict | None]:
        key = lambda k: k if k in self.layer.metrics or ":" not in str(k) else str(k).split(":", 1)[1]  # noqa: E731 - "prior:total_pmpm_py", as the catalog lists it
        metrics, by = [key(k) for k in step.get("metrics") or []], list(step.get("by") or [])
        step = {**step, **({"order_by": key(step["order_by"])} if step.get("order_by") else {})}
        if unknown := [k for k in metrics if k not in self.layer.metrics]:
            return f"refused: {', '.join(unknown)} is not a measure key. Use the keys listed.", None
        scope = self.scope_for(metrics)
        given = {c: v for c, v in (step.get("filters") or {}).items() if c.split(":")[0] not in scope}
        try:
            params, what_if = self.kit.resolve_params(metrics, step.get("params"))
            where, notes = self.kit.resolve({**given, **scope})
            began = time.monotonic()
            cols, rows, sql, footnotes = self.kit.measure(metrics, by, where, step.get("top"), step.get("order_by"),
                                                          bool(step.get("ascending")), params, ROWS + 1)
        except Exception as exc:  # noqa: BLE001 - what the model gets back to fix
            return f"refused: {exc}", None
        ms = int((time.monotonic() - began) * 1000)
        record = {"kind": "compute", "columns": cols, "shown": rows[:ROWS], "metrics": metrics, "by": by, "filters": where,
                  "sql": sql, "ms": ms, "footnotes": footnotes}
        empty = not rows or all(v in (None, 0) for r in rows for c, v in zip(cols, r) if c in metrics)
        from .binames import name_of
        names = ", ".join(f"{k} = \"{name_of(self.layer.metrics[k], k)}\"" for k in metrics)
        head = (f"{'empty' if empty else 'ok'} · {names}" + (f" by {', '.join(by)}" if by else "")
                + f" · filters: {'; '.join(f'{c} = {v}' for c, v in where.items() if c not in scope) or 'none'}"
                + (f" · owner's scope: {'; '.join(f'{c} = {v}' for c, v in scope.items())}" if scope else "")
                + "".join(f" · {n}" for n in [*notes, *what_if]))
        foot = f"\nfootnotes (on screen under the chart): {' '.join(footnotes)}" if footnotes else ""
        if empty:
            try:
                why = self._why_empty(metrics, by, given, scope, step)
            except Exception as exc:  # noqa: BLE001 - a diagnosis that fails never costs the answer
                LOG.warning(f"why empty: {type(exc).__name__}: {exc}")
                why = ""
            return head + why + foot, record
        table = bi._markdown(cols, [[bi._fmt(v) if c in metrics else str(v) for c, v in zip(cols, r)] for r in rows[:ROWS]])
        more = f"\n(more than {ROWS} rows; the first {ROWS} shown)" if len(rows) > ROWS else ""
        return f"{head}\n{table}{more}{foot}", record

    def _why_empty(self, metrics, by, given, scope, step) -> str:
        """Which part of the owner's scope leaves a result with no number: the step again without each one, together."""
        if not scope:
            return ""

        def has(drop):
            try:
                where = self.kit.resolve({**given, **{c: v for c, v in scope.items() if c not in drop}})[0]
                cols, rows, _, _ = self.kit.measure(metrics, by, where, step.get("top"), step.get("order_by"),
                                                    bool(step.get("ascending")), limit=ROWS + 1)
                return any(v not in (None, 0) for r in rows for c, v in zip(cols, r) if c in metrics)
            except Exception:  # noqa: BLE001 - not known is not said
                return None
        tries = [[c] for c in scope] + ([list(scope)] if len(scope) > 1 else [])
        with ThreadPoolExecutor(AT_ONCE) as pool:
            ctxs = [contextvars.copy_context() for _ in tries]  # the caller's span and conversation, as in compute
            got = list(pool.map(lambda ct: ct[0].run(has, ct[1]), zip(ctxs, tries)))
        alone = [f"{c} = {scope[c]}" for c, ok in zip(scope, got) if ok]  # the first len(scope) tries drop one each
        if alone:
            return f" · it has numbers without the owner's {' or without '.join(alone)}"
        if len(scope) > 1 and got[-1]:
            return " · no single part of the owner's scope empties it, but it has numbers without the whole scope"
        if got[-1] is False or (len(scope) == 1 and got[0] is False):
            return " · it is empty even without the owner's scope: the measure has no number for this cut"
        return ""

    def explain(self, metric: str, period: str, now: str, before: str, filters: dict | None = None) -> str:
        """One layer of what drove a change, under the owner's scope, split by a few columns, within a time limit."""
        if metric not in self.layer.metrics:
            return f"refused: {metric} is not a measure key."
        scope = self.scope_for([metric])
        run = copy.copy(self.kit)
        every = self.kit._splits(metric, period)
        cols = ([c for c in self.drivers if c in every] or every)[:SPLITS]
        run._splits = lambda *_: cols
        given = {c: v for c, v in (filters or {}).items() if c.split(":")[0] not in scope}
        out = bi.BIToolkit.explain(run, metric, period, str(now), str(before), {**given, **scope}, depth=1)
        with self._lock:
            for r in run.results:
                if r["seq"] > self.kit._seq:
                    self.kit._keep(r)
        return ("refused: " + out[len("Error: "):]) if out.startswith("Error: ") else out

    def describe(self, metric: str) -> str:
        if metric not in self.layer.metrics:
            return f"refused: {metric} is not a measure key."
        p = insurance.plan(self.catalog, metric)
        parts = f"\nParts: {', '.join(insurance.keys(p))}" if p else ""
        return f"{metric}: {bi.describe(self.layer, metric)}{bi.needs(self.layer, metric)}{parts}\n{self.kit.list_columns([metric])}"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


LOG = logger("analyst")
TRACE_CHARS = 600  # of one tool's input or output in the trace; a refusal is printed whole


def trace(question: str, t: dict) -> str:
    """A question from end to end, in the server's log: each tool call, when it started, what went in and came out."""
    brief = lambda v, n=TRACE_CHARS: (s if len(s := " ".join(str(v).split())) <= n else f"{s[:n]}...")  # noqa: E731
    lines = [f"[trace] {brief(question)}"]
    for at, name, given, got in t["steps"]:
        lines.append(f"  {at:6.1f}s  {name:<12} in:  {brief(json.dumps(given, default=str))}")
        for i, part in enumerate(str(got).split("\n\n")):  # each step of a compute on a line of its own
            lines.append(f"  {'':7}  {'':<12} {'out:' if not i else '    '} {brief(part, 4000 if 'refused' in part else TRACE_CHARS)}")
    lines.append(f"  {time.monotonic() - t['start']:6.1f}s  {'answer':<12} {brief(t['answer'])}")
    return "\n".join(lines)


WRITER = """You are a health-plan financial analyst presenting results to the actuarial and medical-economics team.
Write as you would in a trend review: precise, technical, in payer terms, and grounded only in the results below.

Content
- Use only figures in the results; derive nothing you cannot compute from them (a difference or a percent change of
  two given figures is fine). If a result is empty or refused, state what that means for the question.
- Lead with the finding: the metric, the cell (state, line of business, plan, cohort) and the incurred month
  (the period the results show, at their grain: "<Month> <year>", "Q3 <year>", or the year alone for a yearly figure).
  Two to four sentences and at most six figures in all, however many rows the results hold: an
  analyst summarizes, never recites. A ranking: the top, the next, the gap, and the bottom only if it matters. A
  trend: where it ended, against the prior month and a year earlier, and the 12-month high and low; never month by
  month. With no cell filter the figures are for the total book of business: say "total book", never invent a cohort
  name. "Year over year" compares with the same month a year earlier, and only when that month is in the results;
  "month over month" with the month just before.
- Call each measure by its name in quotes ("Medical PMPM, net paid"), the one the results give beside its key. Never
  write a measure's key, its Power BI field name, underscores or run-together words (not total_pmpmnetpaid_medical,
  not Total_PMPMNetPaid_Medical).
- Speak the team's language: PMPM, member months, utilization per 1,000 (admits, days, ER visits, scripts), unit cost
  (cost per admit, per visit, per script), average length of stay, MLR, risk score and risk-adjusted PMPM, trend
  (month over month, year over year), mix, line of business, cohort.
- When a change is given, quantify it in both forms: absolute PMPM (or per 1,000) and percent. When drivers are
  given, attribute the change: utilization versus unit cost versus mix, with each component's figure.
- Judge a change against its usual month-to-month variation only when the results give that variation; otherwise
  do not call anything significant, material, noise or an outlier.
- Never state a share of a total that the results do not give, never generalize beyond the cells returned, and never
  assert claims completion, IBNR, seasonality or a cause the results do not contain. Do not list what the results
  lack or what cannot be concluded, and do not announce what comes next ("The next cut is ..."): the offer is where
  a missing cut goes.

Form
- Figures with units: PMPM in dollars to two decimals ($952.04 PMPM), percents to one decimal (8.4%), per 1,000 to
  one decimal, large dollars abbreviated ($934.2K, $1.2M). Name the cell for every figure.
- No conversational filler or editorializing ("That gives you", "worth a look", "merit attention", "clearly", "the
  lead is real"). No stock openers ("What stands out is", "Overall", "It is worth noting"). Do not refer to the
  chart, the table, or what is "shown", "visible" or "here"; never mention tools, steps, keys or SQL.
- Close with one offer of the analytic next step these results do not already answer, as a question beginning
  "Would you like", so a reply of "yes" can take it: one metric, one cell named by its value, at most fourteen words
  after "Would you like", naming the cell by its value, never by a figure. Prefer the decomposition an actuary would
  ask for next: "Would you like the utilization
  and unit-cost split of inpatient PMPM in Illinois?", "Would you like Rx PMPM by drug class for Oklahoma?",
  "Would you like Total PMPM trend for Medicare Advantage over the past 12 months?". Never offer what was just
  answered, a breakdown already given, two things at once, or "more detail".
"""


class _Fast:
    """The fast path: Jev's reading turned into the analyst's steps, the answer written by one LLM call."""

    AGENT = "jev"

    def __init__(self, a: "Analyst", folder):
        self.a, self.folder, self._loaded, self._reader = a, folder, None, None
        self.memory: dict[str, dict] = {}  # conversation -> its last answer's question, reading and offer

    def reader(self):
        """The Jev reader, reloaded when the contract or the capture changes; None when off."""
        if self.folder is None:
            return None
        from . import bijev
        stamp = tuple(p.stat().st_mtime if p.exists() else 0
                      for p in (Path(self.folder) / "jev" / "contract.json", Path(self.folder) / "capture.yaml"))
        if stamp != self._loaded:
            self._loaded, self._reader = stamp, bijev.Reader.load(self.folder, self.a)
        return self._reader

    def _ev(self, kind: str, data: dict) -> str:
        return json.dumps({"type": kind, "data": data}, default=str) + "\n"

    def _tool(self, name: str, args, summary: str | None = None) -> str:
        return self._ev("agent_tool_call", {"agent_id": self.AGENT, "tool": name, "args": args,
                                            "status": "started" if summary is None else "completed", "summary": summary or ""})

    async def answer(self, message: str, r, t: dict):
        from . import bijev
        a = self.a
        yield self._ev("agent_status", {"agent_id": self.AGENT, "status": "active", "detail": "Jev read the question"})
        yield self._tool("jev", {"question": message})
        yield self._tool("jev", {}, f"Read as {r.said(a.labels())} in {r.ms} ms")
        await asyncio.to_thread(a._ready.wait, 30)  # the latest month first: a plan without it would have no period
        col = a.date_for([r.measure])
        p = bijev.plan(r, col, a.latest_for(col, [r.measure]))
        results = []
        if p["describe"]:
            yield self._tool("describe", {"metric": p["describe"]})
            with span("tool.describe", **{"tool.name": "describe", "tool.args": {"metric": p["describe"]}}):
                got = await asyncio.to_thread(a.describe, p["describe"])
            results.append(got)
            t["steps"].append((time.monotonic() - t["start"], "describe", {"metric": p["describe"]}, got))
            yield self._tool("describe", {}, got)
        if p["steps"]:
            yield self._tool("compute", {"steps": p["steps"]})
            at = time.monotonic()
            with span("tool.compute", **{"tool.name": "compute", "tool.args": {"steps": p["steps"]}}) as sp:
                got = await asyncio.to_thread(a.compute, p["steps"])
                mark(sp, **{"tool.ms": round((time.monotonic() - at) * 1000), "tool.refused": "refused" in str(got)[:400]})
            results.append(got)
            t["steps"].append((time.monotonic() - t["start"], "compute", {"steps": p["steps"]}, got))
            yield self._tool("compute", {}, got)
        if p["explain"]:
            e = p["explain"]
            yield self._tool("explain", e)
            with span("tool.explain", **{"tool.name": "explain", "tool.args": e}) as sp:
                try:
                    got = await asyncio.wait_for(asyncio.to_thread(a.explain, e["metric"], e["period"], e["now"], e["before"],
                                                                   e["filters"]), EXPLAIN_SECONDS)
                except TimeoutError:
                    got = "refused: the warehouse did not answer in time."
                    mark(sp, **{"tool.refused": True, "tool.timeout": True})
            results.append(got)
            t["steps"].append((time.monotonic() - t["start"], "explain", e, got))
            yield self._tool("explain", {}, got)
        card = None
        if os.environ.get("ANSWER_CARD", "on").lower() != "off":
            with span("answer.card", **{"card.kind": r.kind}) as sp:
                try:
                    card = await asyncio.wait_for(asyncio.to_thread(self.card, r, p), 20)
                except Exception as exc:  # noqa: BLE001 - no card is the page as before, never a failed answer
                    LOG.warning(f"answer card skipped: {type(exc).__name__}: {exc}")
                mark(sp, **{"card.blocks": ",".join((card or {}).get("blocks", {})) or None})
        if card:
            from . import answer_card
            yield self._ev("pbi_card", card)
            if extra := answer_card.summary(card):
                results.append(extra)
        text = await asyncio.to_thread(self.write, message, r, results)
        t["answer"] = text
        yield self._ev("chunk", {"text": text})
        yield self._ev("result", {"type": "analysis", "answer": text})

    def card(self, r, p: dict) -> dict | None:
        """The answer card for this reading (answer_card.py): its rows fetched under the owner's scope."""
        from . import answer_card
        from .bi_agent import ASKER
        a, explain = self.a, None
        a._ready.wait(timeout=30)  # the latest month and the columns' values, read once at start
        if p.get("explain"):
            me = ASKER.get()
            explain = next((x["explain"] for x in reversed(a.kit.results)
                            if x.get("kind") == "explain" and x.get("asker") == me
                            and x["explain"].get("metric") == p["explain"]["metric"]), None)
        col = a.date_for([r.measure])
        return answer_card.build(r.kind, r, a.fetch, date_column=col, latest=a.latest_for(col, [r.measure]), layer=a.layer,
                                 columns=list(a._values or {}), explain=explain)

    async def planner_card(self, message: str, t: dict) -> dict | None:
        """The card for an answer the planner gave, so every answer looks the same: its reading from the steps the
        planner ran (its explain, else the step it showed), else a structured-output classification of the answer,
        held to the measures the planner computed. The card says which in `via`."""
        from .bijev import _TIME_VARIANT, NONE, Reading, reading_of_steps
        a = self.a
        await asyncio.to_thread(a._ready.wait, 30)
        steps = [(name, given or {}) for _, name, given, _ in t["steps"]]
        shown = last_compute(steps)
        used = {str(k).split(":")[-1] for s in shown for k in s.get("metrics") or []}

        def base(k: str) -> str:  # a prior-year or month-ago variant reads as its measure
            plain = _TIME_VARIANT.sub("", k)
            return plain if _TIME_VARIANT.search(k) and plain in a.layer.metrics else k
        explain = next((g for name, g in reversed(steps) if name == "explain" and g.get("metric")), None)
        p: dict = {}
        if explain:
            f = {c: (v if isinstance(v, list) else [v]) for c, v in (explain.get("filters") or {}).items() if ":" not in c}
            same_year = str(explain.get("before", ""))[:4] == str(explain.get("now", ""))[:4]
            yearly = str(explain.get("period", "")).endswith(":year")
            reading = Reading(message, kind="why", measure=base(explain["metric"]), by=NONE, filters=f,
                              period="named_year" if yearly else "last_vs_prior_month" if same_year else "vs_year_ago",
                              year=str(explain.get("now", ""))[:4] if yearly else "")
            p, via = {"explain": {"metric": explain["metric"]}}, "planner steps"
        elif (rd := reading_of_steps(shown, a._latest)) is not None:
            reading = Reading(message, kind=rd["kind"], measure=base(rd["measure"]), by=rd["by"], period=rd["period"],
                              filters=rd["filters"], year=rd.get("year", ""))
            via = "planner steps"
        else:
            reading = await asyncio.to_thread(self.classify, message, t.get("answer", ""), {base(k) for k in used})
            via = "classifier"
        if reading is None or reading.measure not in a.layer.metrics:
            return None
        card = await asyncio.to_thread(self.card, reading, p)
        if card:
            card["via"] = via
        return card

    def classify(self, message: str, answer: str, used: set[str]):
        """What an answer is about, by one structured-output LLM call when its steps do not say: the kind, the
        measure, the column, the period and the values named, each from the model's own options. A measure the
        planner did not compute is refused; a value not in the data is dropped."""
        from . import llm
        from .bijev import NONE, PERIODS, Reading
        a = self.a
        reader = self.reader()
        pool = (list(reader.c["descriptions"]["measures"]) if reader else
                [k for k, m in a.layer.metrics.items() if m.get("status") == "captured" and not m.get("hidden")])
        measures = sorted(k for k in used if k in a.layer.metrics) or sorted(pool)[:250]
        cols = sorted(a._values or {})
        schema = {"type": "object", "additionalProperties": False, "required": ["kind", "measure", "by", "period", "filters"],
                  "properties": {
                      "kind": {"type": "string", "enum": ["level", "rank", "movement", "why", "compare_values", "none"]},
                      "measure": {"type": "string", "enum": measures},
                      "by": {"type": "string", "enum": [*cols, NONE]},
                      "period": {"type": "string", "enum": list(PERIODS)},
                      "filters": {"type": "array", "items": {
                          "type": "object", "additionalProperties": False, "required": ["column", "values"],
                          "properties": {"column": {"type": "string", "enum": cols or [NONE]},
                                         "values": {"type": "array", "items": {"type": "string"}}}}}}}
        names = "; ".join(f"{k}: {a.layer.metrics.get(k, {}).get('label', k)}" for k in measures)
        prompt = (f"Question: {message}\n\nAnswer given:\n{answer[:1500]}\n\nMeasures (key: name): {names}\n\n"
                  "What is this answer about? kind: level (one figure), rank (highest or lowest across a column), movement "
                  "(over time), why (what drove a change), compare_values (two or more named values), none (no measure: a "
                  "greeting, a definition). by: the column it ranks or compares across, else none. filters: the cell the "
                  "figures are for (Member[State] = TX), values as the data spells them.")
        try:
            got = json.loads(llm.complete(prompt, system="You classify health-plan analytics answers. Choose only from the options.",
                                          model=os.environ.get("CARD_CLASSIFIER_MODEL", "gpt-5.4"), timeout=30, schema=schema))
        except Exception as exc:  # noqa: BLE001 - no reading: the answer alone, in the same layout
            LOG.warning(f"card classifier failed: {type(exc).__name__}: {exc}")
            return None
        if got.get("kind") == "none" or got.get("measure") not in measures:
            return None
        known = {c: {str(v).lower(): v for v in vs} for c, vs in (a._values or {}).items()}
        filters = {}
        for f in got.get("filters") or []:
            keep = [known[f["column"]][str(v).lower()] for v in f.get("values") or [] if str(v).lower() in known.get(f["column"], {})]
            if keep:
                filters[f["column"]] = keep
        return Reading(message, kind=got["kind"], measure=got["measure"], by=got.get("by") or NONE,
                       period=got.get("period") or "latest_month", filters=filters)

    def write(self, message: str, r, results: list[str]) -> str:
        """The answer from the numbers, by one LLM call (ANALYST_ANSWER_MODEL, default gpt-5.4)."""
        from . import llm
        prompt = (f"Question: {message}\nRead as: {r.said(self.a.labels())}\n\nResults:\n\n" + "\n\n".join(results))
        model = os.environ.get("ANALYST_ANSWER_MODEL", "gpt-5.4")
        system = WRITER + "\n" + insurance.SAY + "\n\n" + self.a.facts()
        at = time.monotonic()
        with span("llm.write", **{"gen_ai.operation.name": "chat", "gen_ai.request.model": model,
                                  "llm.prompt_chars": len(prompt) + len(system)}) as sp:
            text = llm.complete(prompt, system=system, model=model, timeout=120).strip()
            mark(sp, **{"llm.ms": round((time.monotonic() - at) * 1000), "llm.output_chars": len(text),
                        "gen_ai.completion": text if text_allowed() else None})
        return text


def install(kit, folder=None):
    """(tools, system prompt, wrap), as the server builds the agent from them."""
    a = Analyst(kit, folder)

    async def compute(ctx: RunContext, steps: list[Step]) -> str:
        """Run the numbers the answer needs, all together: one step per number or table. A step has `metrics` (keys),
        and as needed `by` (Table[Column], a date with :year/:quarter/:month), `filters` ({Table[Column]: value or
        [values]}), `top`, `order_by`, `ascending`, what-if `params`, and `show` on the step the answer is about.
        Each result is R<n> ok, empty or refused, with the filters and the owner's scope it ran under."""
        return await asyncio.to_thread(a.compute, [dict(s) for s in steps])

    async def explain(ctx: RunContext, metric: str, period: str, now: str, before: str,
                      filters: dict[str, str | int | float | list[str]] | None = None) -> str:
        """What drove a measure's change between two periods: `period` is the date column with its grain
        (Calendar[Date]:month), `now` and `before` two of its values. One layer down: the slice that carries most of it."""
        job = asyncio.to_thread(a.explain, metric, period, now, before, filters)
        try:
            return await asyncio.wait_for(job, EXPLAIN_SECONDS)
        except TimeoutError:
            return "refused: the warehouse did not answer in time. Answer from the levels you computed."

    async def describe(ctx: RunContext, metric: str) -> str:
        """What a measure is made of, what it needs, its parts, and the columns it can be cut by."""
        return await asyncio.to_thread(a.describe, metric)

    async def values(ctx: RunContext, column: str, filters: dict | None = None) -> str:
        """The values a column holds (Table[Column])."""
        return await asyncio.to_thread(kit.column_values, column, filters)

    async def find_metrics(ctx: RunContext, query: str) -> str:
        """Measures that match business words ("paid", "readmission rate"), for one not plainly in the list."""
        keys = a.catalog.query(query)[:12]
        return "\n".join(f"- {k}: {a.layer.metrics[k].get('label', k)}" for k in keys if k in a.layer.metrics) or "none match"

    def budgeted(fn):
        @functools.wraps(fn)  # the runtime reads the arguments and the description from the tool itself
        async def run(ctx: RunContext = None, **kw):
            t = TURN.get()
            if t is not None:
                t["calls"] += 1
                t["tools"].append(fn.__name__)
                if t["calls"] > MAX_CALLS or time.monotonic() - t["start"] > TURN_SECONDS:
                    t.setdefault("steps", []).append((time.monotonic() - t["start"], fn.__name__, kw, ENOUGH))
                    return ENOUGH
            at = time.monotonic()
            with span(f"tool.{fn.__name__}", **{"tool.name": fn.__name__, "tool.args": kw}) as sp:
                try:
                    out = await fn(ctx, **kw)
                except Exception as exc:  # noqa: BLE001 - a tool that breaks is said to the model, never the end of the answer
                    LOG.exception(f"{fn.__name__} failed")
                    out = f"refused: {fn.__name__} failed ({type(exc).__name__}: {exc}). Answer from what you have."
                mark(sp, **{"tool.ms": round((time.monotonic() - at) * 1000), "tool.refused": str(out).startswith("refused")})
            if t is not None:
                t.setdefault("steps", []).append((at - t["start"], fn.__name__, kw, out))
            return out
        return run

    jev = _Fast(a, folder)  # ANALYST_PLANNER=jev: Jev decides the plan when it is sure (docs/powerbi/JEV_SPEC.md)

    def wrap(orch):
        inner, base = orch.stream, orch._system_prompt
        temp = os.environ.get("ANALYST_TEMPERATURE", "0")
        if getattr(orch, "_model_name", None) and not getattr(orch, "_chat_model", None) and temp != "none":
            from .agent_runtime import chat_openai
            orch._chat_model = lambda http: chat_openai(model=orch._model_name, api_key=orch._api_key, base_url=orch._base_url,
                                                        http_async_client=http, max_retries=2, temperature=float(temp))

        async def stream(message, session_id="default", **kw):
            t = {"calls": 0, "start": time.monotonic(), "n": 0, "tools": [], "steps": [], "answer": "", "path": "planner"}
            TURN.set(t)
            reading = None
            with span("analyst.turn", **{"analyst.model": a.layer.model, "session.id": session_id,
                                         "analyst.question": message if text_allowed() else None}) as turn:
                try:
                    if (reader := jev.reader()) is not None:
                        with span("jev.read", **{"jev.cutoff": reader.cut, "jev.follow_up": session_id in jev.memory}) as sp:
                            reading = await reader.read(message, previous=jev.memory.get(session_id))
                            mark(sp, **{"jev.decided": reading.decided, "jev.kind": reading.kind, "jev.measure": reading.measure,
                                        "jev.by": reading.by, "jev.period": reading.period, "jev.filters": reading.filters or None,
                                        "jev.confidence": reading.confidence, "jev.via": reading.via or None,
                                        "jev.fallback": reading.why or None, "jev.ms": reading.ms})
                        t["steps"].append((time.monotonic() - t["start"], "jev", {"question": message},
                                           reading.said(a.labels()) if reading.decided else f"falls back: {reading.why}"))
                        if reading.decided:
                            try:
                                t["path"] = "fast"
                                async for line in jev.answer(message, reading, t):
                                    yield line
                                return
                            except Exception as exc:  # noqa: BLE001 - the planner answers instead, said in the log
                                t["path"] = "planner (fast path failed)"
                                LOG.warning(f"jev fast path failed, the planner answers: {type(exc).__name__}: {exc}")
                    held = None  # the planner's result, sent after its card so the page has both together
                    async for line in inner(message, session_id=session_id, system_prompt=f"{base}\n\n{await asyncio.to_thread(a.facts)}", **kw):
                        if '"type": "result"' in line[:40] or '"type": "error"' in line[:40]:
                            d = json.loads(line).get("data") or {}
                            t["answer"] = d.get("answer") or (f"error: {d.get('message')}" if d.get("message") else t["answer"])
                            if '"type": "result"' in line[:40] and d.get("type") != "chat":
                                held = line
                                continue
                        yield line
                    if held is not None:
                        if os.environ.get("ANSWER_CARD", "on").lower() != "off":
                            with span("answer.card", **{"card.path": "planner"}) as sp:
                                try:
                                    card = await asyncio.wait_for(jev.planner_card(message, t), 25)
                                except Exception as exc:  # noqa: BLE001 - no card: the same layout, the answer alone
                                    card = None
                                    LOG.warning(f"planner card skipped: {type(exc).__name__}: {exc}")
                                mark(sp, **{"card.kind": (card or {}).get("kind"), "card.via": (card or {}).get("via"),
                                            "card.blocks": ",".join((card or {}).get("blocks", {})) or None})
                            if card:
                                yield jev._ev("pbi_card", card)
                        yield held
                finally:
                    if jev.folder is not None:  # what the next message may follow up on: this answer's reading and its offer
                        from .bijev import offer_of, reading_of_steps
                        shown = last_compute([(name, given or {}) for _, name, given, _ in t["steps"]])
                        jev.memory[session_id] = {"question": message, "offer": offer_of(t["answer"]),
                                                  "reading": reading.plain() if reading is not None and reading.decided
                                                  else reading_of_steps(shown, a._latest)}
                    took = time.monotonic() - t["start"]
                    mark(turn, **{"analyst.path": t["path"], "analyst.ms": round(took * 1000), "analyst.tool_calls": t["calls"],
                                  "analyst.tools": ",".join(t["tools"] or [s[1] for s in t["steps"] if s[1] != "jev"]) or None,
                                  "analyst.answer": t["answer"] if text_allowed() else None,
                                  "analyst.answer_chars": len(t["answer"] or "")})
                    info(LOG, "answered", seconds=round(took, 2), path=t["path"], session=session_id,
                         kind=getattr(reading, "kind", None) if reading is not None and reading.decided else None,
                         confidence=getattr(reading, "confidence", None) if reading is not None and reading.decided else None,
                         fallback=reading.why if reading is not None and not reading.decided else None,
                         tools=",".join(t["tools"] or [s[1] for s in t["steps"] if s[1] != "jev"]) or "none")
                    if os.environ.get("DESK_TRACE", "on").lower() != "off":
                        LOG.info(trace(message, t))

        orch.stream = stream
        return orch

    tools = [budgeted(f) for f in (compute, explain, describe, values, find_metrics)]
    return tools, a.prompt(), wrap
