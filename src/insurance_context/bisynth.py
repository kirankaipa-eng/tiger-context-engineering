"""Synthetic rows for a captured Power BI model, so its metrics can run without the warehouse.

    build(layer, db, rows=2000, seed=7) -> {table: row count}
    python -m insurance_context.bisynth <capture dir> [--rows N] [--seed S] [--db FILE]

Writes every captured table at the warehouse name the capture assumes (`pilot.<schema>.<table>`) into
a DuckDB file named after its catalog (default: beside capture.yaml), so `ontiq --db` and the capture's
own compiler read the same data. The spec is docs/powerbi/ONTIQ_SPEC.md, "Synthetic data":

- tables a join points to are made first, so foreign keys draw from keys that exist; 3% are orphans
- one-side keys are unique: integers 1..n, `...DayId`/`...DateId` as yyyymmdd of a month end, text
  keys the values measures compare them to
- every literal a captured filter or formula compares a column to is among its values, with one
  value that matches none
- dates are month ends over 36 months; Year, Month and MonthName follow the row's date
- the same seed gives the same rows
"""

from __future__ import annotations

import argparse
import calendar
import random
import re
import sys
from datetime import date
from pathlib import Path

import duckdb

from .bilayer import BILayer, parse_ref

MONTHS = 36
LAST = date(2025, 12, 31)
ORPHANS = 0.03
_COL = r"\{('(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_ ]*)\[([^\]]+)\]\}"
_LIT = r"'(?:[^']|'')*'|-?\d+(?:\.\d+)?"
_CMP = re.compile(_COL + rf"\s*(?:=|<>|!=|>=|<=|>|<)\s*({_LIT})")
_IN = re.compile(_COL + r"\s+(?:NOT\s+)?IN\s*\(([^)]*)\)", re.IGNORECASE)
_DAYID = re.compile(r"(day|date)_?id$", re.IGNORECASE)
_SQL = {"int64": "BIGINT", "double": "DOUBLE", "decimal": "DOUBLE", "string": "VARCHAR", "boolean": "BOOLEAN",
        "dateTime": "DATE", "date": "DATE"}


def month_ends() -> list[date]:
    out, y, m = [], LAST.year, LAST.month
    for _ in range(MONTHS):
        out.append(date(y, m, calendar.monthrange(y, m)[1]))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


def _table(t: str) -> str:
    return t[1:-1].replace("''", "'") if t.startswith("'") else t


def _value(text: str):
    text = text.strip()
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    return float(text) if "." in text else int(text)


def literals(layer: BILayer) -> dict[tuple[str, str], list]:
    """Every value a captured metric compares a column to, per (table, column), in first-seen order."""
    out: dict[tuple[str, str], list] = {}
    texts = []
    for m in layer.metrics.values():
        texts += list(m.get("filter") or []) + [m.get("formula") or "", m.get("expr") or ""]
    for text in texts:
        for t, c, v in _CMP.findall(text):
            out.setdefault((_table(t), c), []).append(_value(v))
        for t, c, vs in _IN.findall(text):
            out.setdefault((_table(t), c), []).extend(_value(v) for v in re.findall(_LIT, vs))
    for p in (layer.spec.get("parameters") or {}).values():  # a slicer table holds its choices
        if p.get("table") and p.get("column"):
            out.setdefault((p["table"], p["column"]), []).extend(p.get("choices") or [])
    return {k: list(dict.fromkeys(v)) for k, v in out.items()}


def _cast(v, typ: str):
    if v is None:
        return None
    if typ == "int64":
        return int(v) if isinstance(v, (int, float)) or str(v).lstrip("-").isdigit() else None
    if typ in ("double", "decimal"):
        return float(v) if isinstance(v, (int, float)) else None
    if typ in ("dateTime", "date"):
        return v if isinstance(v, date) else None
    if typ == "boolean":
        return bool(v)
    return str(v)


class _Gen:
    def __init__(self, layer: BILayer, rows: int, seed: int):
        self.layer, self.rows, self.rnd = layer, rows, random.Random(seed)
        self.lits = literals(layer)
        self.dates = month_ends()
        self.keys: dict[tuple[str, str], list] = {}   # (table, column) -> the one side's values
        self.fk: dict[tuple[str, str], tuple[str, str]] = {}  # many-side column -> one-side column
        self.one: set[tuple[str, str]] = set()
        for j in layer.spec.get("joins") or []:
            (ft, fc, _), (tt, tc, _) = parse_ref(j["from"]), parse_ref(j["to"])
            self.one.add((tt, tc))
            self.fk.setdefault((ft, fc), (tt, tc))

    def order(self) -> list[str]:
        """Tables a join points to before the tables that point to them (cycles broken by name)."""
        deps = {t: set() for t in self.layer.tables}
        for (ft, _), (tt, _) in self.fk.items():
            if ft != tt and ft in deps and tt in deps:
                deps[ft].add(tt)
        done: list[str] = []
        while deps:
            ready = sorted(t for t, d in deps.items() if not d - set(done)) or [min(deps)]
            for t in ready:
                done.append(t)
                del deps[t]
        return done

    def size(self, table: str) -> int:
        cols = self.layer.tables[table].get("columns") or {}
        keys = [c for c in cols if (table, c) in self.one]
        if not keys:
            return self.rows
        if any(_DAYID.search(c) or cols[c].get("type") in ("dateTime", "date") for c in keys):
            return MONTHS
        lits = max((len(self.lits.get((table, c), [])) for c in cols), default=0)
        return max(lits + 5, 12)

    def key(self, table: str, col: str, typ: str, n: int) -> list:
        lits = [v for v in self.lits.get((table, col), []) if _cast(v, typ) is not None]
        if _DAYID.search(col) and typ == "int64":
            vals = [int(d.strftime("%Y%m%d")) for d in self.dates]
        elif typ in ("dateTime", "date"):
            vals = list(self.dates)
        elif typ == "int64":
            vals = list(dict.fromkeys([int(v) for v in lits] + list(range(1, n + 1))))
        else:
            vals = list(dict.fromkeys([str(v) for v in lits] + [f"{col} {i}" for i in range(1, n + 1)]))
        return vals[:n]  # n is MONTHS for a dated key and covers the literals otherwise: unique

    def table(self, table: str) -> tuple[list[str], list[str], list[tuple]]:
        cols = self.layer.tables[table].get("columns") or {}
        n = self.size(table)
        when = [self.dates[i % MONTHS] if n == MONTHS else self.rnd.choice(self.dates) for i in range(n)]
        data: dict[str, list] = {}
        for col, c in cols.items():
            typ = c.get("type") or "string"
            if (table, col) in self.one:
                data[col] = self.key(table, col, typ, n)  # a dated key lists the months in order
                self.keys[(table, col)] = data[col]
            elif (table, col) in self.fk and self.keys.get(self.fk[(table, col)]):
                pool = self.keys[self.fk[(table, col)]]
                data[col] = [self.orphan(typ) if self.rnd.random() < ORPHANS else self.pick(pool, when[i])
                             for i in range(n)]
            else:
                data[col] = [self.plain(table, col, typ, when[i], i) for i in range(n)]
        names = list(cols)
        types = [_SQL.get(cols[c].get("type") or "string", "VARCHAR") for c in names]
        return names, types, [tuple(_cast(data[c][i], cols[c].get("type") or "string") for c in names)
                              for i in range(n)]

    def pick(self, pool: list, when: date):
        """A key from the one side; a dated one is the row's own month, so its dates agree."""
        dated = [v for v in pool if v in (when, int(when.strftime("%Y%m%d")))]
        return dated[0] if dated else self.rnd.choice(pool)

    def orphan(self, typ: str):
        return {"int64": -1, "string": "orphan"}.get(typ)

    def plain(self, table: str, col: str, typ: str, when: date, i: int):
        lits = self.lits.get((table, col))
        if lits:  # each compared value, and one that matches none
            pool = lits + (["other"] if typ == "string" else [max((v for v in lits if isinstance(v, (int, float))),
                                                                   default=0) + 1])
            return pool[i % len(pool)]
        low = col.lower()
        if typ in ("dateTime", "date"):
            return when
        if typ == "int64":
            if _DAYID.search(col):
                return int(when.strftime("%Y%m%d"))
            if low.endswith(("year", "yearid")):
                return when.year
            if low in ("month", "monthnumber", "monthno"):
                return when.month
            return self.rnd.randint(0, 20)
        if typ in ("double", "decimal"):
            if "score" in low or "risk" in low:
                return round(self.rnd.uniform(0, 3), 4)
            return round(self.rnd.uniform(1, 1000), 2)
        if typ == "boolean":
            return self.rnd.random() < 0.5
        if "monthname" in low:
            return when.strftime("%B")
        if "mmm" in low:
            return when.strftime("%b-%Y")
        return f"{col} {i % 5}"


def build(layer: BILayer, db: str | Path, rows: int = 2000, seed: int = 7) -> dict[str, int]:
    """Writes synthetic rows for every table with a warehouse name into `db`; returns the counts."""
    db = Path(db)
    if db.exists():
        db.unlink()
    con = duckdb.connect(str(db))
    gen = _Gen(layer, rows, seed)
    counts = {}
    try:
        for table in gen.order():
            target = layer.tables[table].get("table")
            names, types, values = gen.table(table)
            if not target or not names:
                continue
            parts = target.split(".")
            if len(parts) == 3 and parts[0] != db.stem:
                raise ValueError(f"{table}: {target} is in catalog {parts[0]}, the file is {db.name}")
            schema, name = (parts[-2], parts[-1]) if len(parts) >= 2 else ("main", parts[-1])
            con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            cols = ", ".join(f'"{layer.tables[table]["columns"][c].get("column") or c}" {t}' for c, t in zip(names, types))
            con.execute(f'CREATE TABLE "{schema}"."{name}" ({cols})')
            con.executemany(f'INSERT INTO "{schema}"."{name}" VALUES ({", ".join("?" * len(names))})', values)
            counts[table] = len(values)
    finally:
        con.close()
    first = month_ends()[0]
    Path(str(db) + ".about").write_text(  # what the data is, said wherever the warehouse is described
        f"synthetic data from bisynth (seed {seed}), not real rows: {first:%b %Y} to {LAST:%b %Y}, "
        f"{rows} rows per fact table", encoding="utf-8")
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m insurance_context.bisynth", description=__doc__.split("\n")[0])
    ap.add_argument("capture", help="a folder with capture.yaml (ictx pbi import --out)")
    ap.add_argument("--rows", type=int, default=2000, help="rows per fact table")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--db", help="the DuckDB file (default: <catalog>.duckdb beside capture.yaml)")
    a = ap.parse_args(argv)
    layer = BILayer.load(a.capture)
    catalog = (layer.spec.get("warehouse") or {}).get("catalog") or "pilot"
    db = Path(a.db) if a.db else Path(a.capture) / f"{catalog}.duckdb"
    counts = build(layer, db, a.rows, a.seed)
    print(f"{layer.model}: {len(counts)} tables, {sum(counts.values())} rows -> {db}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
