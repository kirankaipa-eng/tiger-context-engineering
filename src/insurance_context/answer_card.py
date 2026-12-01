"""The answer card: what the page draws beside a fast-path answer (docs/powerbi/ANSWER_CARD_SPEC.md).

One card per answer, built by code from queries the engine ran, never by the LLM:

- the headline (the figure, the cell it is for, the month) and its comparisons (the month before, a year earlier);
- blocks of evidence, as the question's kind calls for them: `trend` (25 months, so this year can lie over the last),
  `index` (the cell's segments against the cell), `rank` (leader, runner-up, gap, floor), `bridge` and `mix` (the
  driver of a change, from explain), `rect` (utilization x unit cost, when the measure is their product), `table`;
- each block's title, a finding stated from its own numbers ("GLP-1 PMPM in Texas more than doubled in a year"),
  in two wordings: `title` for the standard visual, `fused` for the fused one (the page's setting picks the visual).

`build(kind, reading, fetch, ...)` asks `fetch(steps) -> [record]` for the rows it needs (the analyst's own compute,
under the owner's scope, kept out of the page's results); everything else here is arithmetic on those rows.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from .binames import humanize, name_of

STATE_NAMES = {"AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
               "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
               "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
               "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
               "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
               "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
               "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
               "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
               "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
               "WI": "Wisconsin", "WY": "Wyoming"}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
SERIES_MONTHS = 25  # this year's 13 and the 12 before them: the ribbon lays this year over the last
BREAKDOWN = [r"line of business|\blob\b", r"\bplan\b", r"product", r"funding", r"segment", r"risk band", r"age band"]
TOTAL = "the total book"
RECT_TOLERANCE = 0.015  # utilization x unit cost / 12,000 within 1.5% of the PMPM, in both months, or no rectangle


# ------------------------------------------------------------------ figures as people say them

def unit_of(fmt: str | None, name: str = "") -> str:
    """Money, percent or a number: from the measure's format, else (a model that sets none) from its name."""
    f = fmt or ""
    if f:
        return "money" if "$" in f else "percent" if "%" in f else "number"
    if re.search(r"pmpm|pepm|pmpy|paid|allowed|cost|spend|amount|billed|premium|dollar", name, re.I) \
            and not re.search(r"per 1,?000|perk|_pct|%|percent|count|visits|admits|days", name, re.I):
        return "money"
    return "percent" if re.search(r"_pct\b|_pct_|%|percent", name, re.I) else "number"


def say(v: float | None, unit: str, fmt: str | None = None) -> str:
    """$952.00 · $16,746 · $934.2K · 16.8% · 155.1 · 3,820."""
    if v is None:
        return "–"
    if unit == "percent":
        return f"{v * 100:.1f}%"
    if unit == "money":
        a = abs(v)
        s = (f"{a:,.2f}" if a < 1000 else f"{a:,.0f}" if a < 100_000 else f"{a / 1e3:,.1f}K" if a < 1e6 else f"{a / 1e6:,.1f}M")
        return ("-" if v < 0 else "") + "$" + s
    decimals = len(m.group(1)) if (m := re.search(r"\.(0+)", fmt or "")) else (1 if abs(v) < 1000 and v != int(v) else 0)
    return f"{v:,.{decimals}f}"


def delta(v: float, unit: str, fmt: str | None = None) -> str:
    """A change: +$38.73 · -1.2 pts · +7.1."""
    if unit == "percent":
        return f"{v * 100:+.1f} pts"
    s = say(abs(v), unit, fmt)
    return ("+" if v >= 0 else "-") + s


def pct(now: float | None, before: float | None) -> float | None:
    return None if now is None or not before else now / before - 1


def say_pct(p: float | None) -> str:
    return "–" if p is None else f"{p * 100:+.1f}%"


def month_name(m: str) -> str:
    """'2026-09' -> 'Sep 2026'."""
    return f"{MONTHS[int(m[5:7]) - 1]} {m[:4]}" if re.match(r"^\d{4}-\d{2}", str(m)) else str(m)


def back(month: str, n: int) -> str:
    y, mm = int(month[:4]), int(month[5:7]) - n
    while mm <= 0:
        y, mm = y - 1, mm + 12
    return f"{y}-{mm:02d}"


def cell_name(filters: dict, plain: Callable[[str], str] = lambda c: c) -> str:
    """What the figures are for: 'Texas', 'Medicare Advantage in Texas', or 'the total book'."""
    parts = []
    for col, vals in (filters or {}).items():
        if ":" in col:
            continue
        vs = vals if isinstance(vals, list) else [vals]
        names = [STATE_NAMES.get(str(v), str(v)) if re.search(r"state\]$", col, re.I) else str(v) for v in vs]
        parts.append(" and ".join(names))
    return " in ".join(parts) if parts else TOTAL


def short(name: str) -> str:
    return STATE_NAMES.get(name, name)


# ------------------------------------------------------------------ the blocks

def comparisons(series: list[tuple[str, float]], latest: str) -> list[dict]:
    at = dict(series)
    now = at.get(latest)
    out = []
    for label, m in (("MoM", back(latest, 1)), ("YoY", back(latest, 12))):
        if now is not None and at.get(m) is not None:
            out.append({"basis": label, "month": m, "value": at[m], "change": now - at[m], "pct": pct(now, at[m])})
    return out


def trend_block(series: list[tuple[str, float]], latest: str, label: str, cell: str, unit: str, fmt: str | None) -> dict | None:
    at = {m: v for m, v in series if v is not None}
    if latest not in at:
        return None
    window = [back(latest, i) for i in range(12, -1, -1)]  # 13 months: the latest and the same month a year earlier
    shown = [(m, at[m]) for m in window if m in at]
    if len(shown) < 3:
        return None
    now, base = at[latest], at.get(window[0])
    hi = max(shown, key=lambda x: x[1])
    lo = min(shown, key=lambda x: x[1])
    yoy = pct(now, base)
    what = label if cell == TOTAL else f"{label} in {cell}"
    if yoy is None:
        title = f"{what}, the last {len(shown)} months"
    elif yoy >= 2:
        title = f"{what} more than tripled in a year"
    elif yoy >= 1:
        title = f"{what} more than doubled in a year"
    elif abs(yoy) < 0.01:
        title = f"{what} held flat over the year"
    else:
        title = f"{what} {'rose' if yoy > 0 else 'fell'} {abs(yoy) * 100:.1f}% in a year"
    # the ribbon: each of the last twelve months against the same month a year before
    pairs = [(m, at[m], at.get(back(m, 12))) for m in window[1:] if m in at]
    pairs = [(m, a, b) for m, a, b in pairs if b is not None]
    fused = title
    if len(pairs) >= 6:
        above = sum(1 for _, a, b in pairs if a > b)
        gaps = [a - b for _, a, b in pairs]
        if above == len(pairs):
            fused = "Every month ran above the same month last year"
        elif above == 0:
            fused = "Every month ran below the same month last year"
        else:
            fused = f"{above} of {len(pairs)} months ran above the same month last year"
        if above in (0, len(pairs)) and gaps[0] and gaps[-1] / gaps[0] >= 1.9:
            times = gaps[-1] / gaps[0]
            fused += ", and the gap " + ("doubled" if times < 2.5 else "tripled" if times < 3.5 else f"grew {times:.0f}-fold")
        elif above in (0, len(pairs)) and gaps[0] and gaps[-1] / gaps[0] <= 0.5:
            fused += ", and the gap narrowed"
    return {"series": [{"month": m, "value": v} for m, v in series if v is not None],
            "window": [m for m, _ in shown], "now": {"month": latest, "value": now},
            "base": {"month": window[0], "value": base} if base is not None else None,
            "high": {"month": hi[0], "value": hi[1]}, "low": {"month": lo[0], "value": lo[1]},
            "yoy": yoy, "title": title, "fused": fused,
            "ribbon": [{"month": m, "value": a, "year_before": b} for m, a, b in pairs]}


def index_block(rows: list[tuple[str, float]], column: str, ref: float, cell: str, unit: str, fmt: str | None,
                year_ago: float | None = None) -> dict | None:
    rows = [(str(n), v) for n, v in rows if v is not None]
    if len(rows) < 2 or not ref:
        return None
    rows.sort(key=lambda x: -x[1])
    top, low = rows[0], rows[-1]
    times = top[1] / ref
    ref_name = cell if cell.startswith("the ") else f"the {cell}"
    title = (f"{top[0]} runs at {times:.1f}× {ref_name} level" if times >= 1.05
             else f"Every {re.sub(r' (description|desc|name|code)$', '', humanize(column).lower())} sits close to {ref_name} level")
    fused = title
    if year_ago:
        moved = ref - year_ago
        fused = f"{cell[0].upper() + cell[1:]} {'rose' if moved >= 0 else 'fell'} {say(abs(moved), unit, fmt)} in a year"
    return {"column": column, "rows": [{"name": n, "value": v, "index": v / ref} for n, v in rows],
            "reference": {"name": cell, "value": ref}, "year_ago": year_ago, "title": title, "fused": fused,
            "low": {"name": low[0], "index": low[1] / ref}}


def rank_block(rows: list[tuple[str, float]], column: str, unit: str, fmt: str | None) -> dict | None:
    rows = [(str(n), v) for n, v in rows if v is not None]
    if len(rows) < 2:
        return None
    rows.sort(key=lambda x: -x[1])
    (ln, lv), (rn, rv), (fn, fv) = rows[0], rows[1], rows[-1]
    gap = lv - rv
    title = f"{short(ln)} leads {short(rn)} by {say(gap, unit, fmt)} ({abs(pct(lv, rv) or 0) * 100:.1f}%)"
    near = [(n, v) for n, v in rows[1:] if lv - v <= 0.1 * abs(lv)]
    far = rows[-1] if rows[-1] not in near else None
    if near and far:
        names = " and ".join(short(n) for n, _ in near) if len(near) <= 2 else f"{len(near)} {column.lower()}s"
        fused = (f"{names} {'sits' if len(near) == 1 else 'sit'} within {say(lv - near[-1][1], unit, fmt)} of {short(ln)}; "
                 f"{short(far[0])} is {say(lv - far[1], unit, fmt)} back")
    else:
        fused = title
    return {"column": column, "rows": [{"name": n, "label": short(n), "value": v, "behind": lv - v} for n, v in rows],
            "leader": {"name": ln, "label": short(ln), "value": lv}, "runner_up": {"name": rn, "label": short(rn), "value": rv, "gap": gap},
            "floor": {"name": fn, "label": short(fn), "value": fv}, "near": [n for n, _ in near], "title": title, "fused": fused}


def bridge_blocks(explain: dict, unit: str, fmt: str | None) -> tuple[dict | None, dict | None]:
    """The first split of explain's path: the driver's share of the change (carries) against its share of the base
    (held). Explain's later levels are shares of their parent's change, so only the first is drawn in dollars."""
    before, after = explain.get("total_before"), explain.get("total_after")
    steps = [s for s in explain.get("steps") or [] if not s.get("finer")]
    if before is None or after is None or not steps:
        return None, None
    s = steps[0]
    change = after - before
    part = s["carries"] * change
    driver = f"{s['value']}"
    word = "increase" if change >= 0 else "decrease"
    share = "all" if s["carries"] >= 0.995 else f"{s['carries'] * 100:.1f}%"
    bridge = {"before": before, "after": after, "change": change, "driver": {"name": driver, "column": s["by"],
              "part": part, "carries": s["carries"], "held": s["held"]}, "rest": change - part,
              "title": (f"All of the {word} came through {driver}" if share == "all" else
                        f"{driver} {'added' if part >= 0 else 'took off'} {say(abs(part), unit, fmt)} of the "
                        f"{say(abs(change), unit, fmt)}"),
              "fused": f"{driver} carries {share} of the {word}"}
    mix = {"name": driver, "column": s["by"], "held": s["held"], "carries": s["carries"],
           "title": f"{s['held'] * 100:.1f}% of the base, {share} of the {word}",
           "fused": f"{driver}: {s['held'] * 100:.1f}% of the base, {share} of the {word}"}
    return bridge, mix


def rect_block(pmpm: tuple[float, float], util: tuple[float, float], cost: tuple[float, float], months: tuple[str, str],
               labels: tuple[str, str]) -> dict | None:
    """PMPM = utilization per 1,000 x unit cost / 12,000, drawn as a rectangle. The change splits exactly into
    a unit-cost strip, a utilization strip and the corner where both moved."""
    (p0, p1), (u0, u1), (c0, c1) = pmpm, util, cost
    if not all(x and x > 0 for x in (p0, p1, u0, u1, c0, c1)):
        return None
    if any(abs(u * c / 12000 / p - 1) > RECT_TOLERANCE for u, c, p in ((u0, c0, p0), (u1, c1, p1))):
        return None
    price, volume, both = u0 * (c1 - c0) / 12000, (u1 - u0) * c0 / 12000, (u1 - u0) * (c1 - c0) / 12000
    total = price + volume + both
    lead = "price" if abs(price) > 2 * abs(volume) else "volume" if abs(volume) > 2 * abs(price) else None
    head = {"price": f"Mostly price: {labels[1].lower()} added", "volume": f"Mostly volume: {labels[0].lower()} added"}
    title = (f"{head[lead]} {say(abs(price if lead == 'price' else volume), 'money')} of the {say(abs(total), 'money')}"
             if lead else f"Price and volume both moved: {say(price, 'money')} and {say(volume, 'money')}")
    fused = {"price": "The rectangle grew upward: price, not volume", "volume": "The rectangle grew sideways: volume, not price",
             None: "The rectangle grew both ways: price and volume"}[lead]
    return {"months": list(months), "pmpm": [p0, p1], "util": {"label": labels[0], "values": [u0, u1]},
            "cost": {"label": labels[1], "values": [c0, c1]},
            "effects": {"price": price, "volume": volume, "both": both, "total": total}, "title": title, "fused": fused}


def table_block(trend: dict, unit: str, fmt: str | None) -> dict:
    rows = [{"label": month_name(trend["now"]["month"]), "value": trend["now"]["value"]}]
    at = {x["month"]: x["value"] for x in trend["series"]}
    for basis, m in (("MoM", back(trend["now"]["month"], 1)), ("YoY", back(trend["now"]["month"], 12))):
        if m in at:
            rows.append({"label": month_name(m), "value": at[m], "pct": pct(trend["now"]["value"], at[m]), "basis": basis})
    rows += [{"label": f"12-month high ({month_name(trend['high']['month'])})", "value": trend["high"]["value"]},
             {"label": f"12-month low ({month_name(trend['low']['month'])})", "value": trend["low"]["value"]}]
    return {"rows": rows, "title": f"{month_name(trend['now']['month'])} against its own history"}


# ------------------------------------------------------------------ the card

def breakdown_column(columns: list[str], used: set[str]) -> str | None:
    """The column a level is split by: a line of business, else a plan, a product ... one the cell does not fix. A
    code column gives way to its table's description or name (MarketSegmentCode -> MarketSegmentDescription), so the
    card reads "Large Group", not "LG"."""
    for pattern in BREAKDOWN:
        for c in columns:
            if c not in used and re.search(pattern, c.split("[")[-1], re.I):
                return worded(c, columns, used)
    return None


def worded(col: str, columns: list[str], used: set[str]) -> str:
    table, name = col.split("[")[0], col.split("[")[-1].rstrip("]")
    stem = re.sub(r"(code|cd|id)$", "", name, flags=re.I)
    if stem == name:
        return col
    for suffix in ("Description", "Desc", "Name"):
        for c in columns:
            if c not in used and c.split("[")[0] == table and c.split("[")[-1].rstrip("]").lower() == (stem + suffix).lower():
                return c
    return col


def rows_of(rec: dict | None, key_cols: list[str], metric: str) -> list[tuple]:
    if not rec:
        return []
    cols = rec["columns"]
    ix = [cols.index(c) for c in key_cols]
    m = cols.index(metric)
    out = []
    for r in rec.get("shown") or []:
        v = r[m]
        out.append((*(r[i] for i in ix), float(v) if v is not None else None))
    return out


def build(kind: str, reading, fetch: Callable[[list[dict]], list[dict | None]], *, date_column: str | None,
          latest: str | None, layer, columns: list[str], explain: dict | None = None,
          plain: Callable[[str], str] = lambda c: c.split("[")[-1].rstrip("]")) -> dict | None:
    """The card for a decided reading, or None (a definition, no dates, nothing computed)."""
    if kind == "definition" or not date_column or not latest:
        return None
    if getattr(reading, "period", "") in ("named_year", "by_year"):
        return build_years(kind, reading, fetch, date_column=date_column, latest=latest, layer=layer, columns=columns,
                           explain=explain, plain=plain)
    m = reading.measure
    meta = layer.metrics.get(m, {})
    label, fmt = name_of(meta, m), meta.get("format")
    unit = unit_of(fmt, f"{label} {m}")
    per = f"{date_column}:month"
    filters = {c: v for c, v in (reading.filters or {}).items()}
    cell = cell_name(filters)
    window = [back(latest, i) for i in range(SERIES_MONTHS - 1, -1, -1)]
    by = None if reading.by in (None, "none") else reading.by

    steps = {"series": {"metrics": [m], "by": [per], "filters": {**filters, per: window}}}
    if kind == "level":
        col = breakdown_column(columns, set(filters))
        if col:
            steps["breakdown"] = {"metrics": [m], "by": [col], "filters": {**filters, per: latest}}
    if kind in ("rank", "rank_movement", "compare_values") and by:
        steps["rank"] = {"metrics": [m], "by": [by], "filters": {**filters, per: latest}, "order_by": m}
    if kind == "why" and explain and unit == "money" and "pmpm" in (label.lower() + m):
        utils = [k for k in layer.metrics if re.search(r"per_1_?000$", k)]
        costs = [k for k in layer.metrics if k.startswith("cost_per_")]
        if utils and costs:
            steps["pair"] = {"metrics": [m, *utils, *costs], "by": [per],
                             "filters": {**filters, per: [explain["before"], explain["now"]]}}
    names = list(steps)
    got = dict(zip(names, fetch([steps[n] for n in names])))

    series = [(str(mo)[:7], v) for mo, v in rows_of(got.get("series"), [per], m)]
    at = dict(series)
    blocks: dict = {}
    trend = trend_block(series, latest, label, cell, unit, fmt)
    if trend:
        blocks["trend"] = trend
        blocks["table"] = table_block(trend, unit, fmt)
    if "breakdown" in got and at.get(latest):
        col = steps["breakdown"]["by"][0]
        idx = index_block([(n, v) for n, v in rows_of(got["breakdown"], [col], m)], plain(col), at[latest], cell, unit, fmt,
                          year_ago=at.get(back(latest, 12)))
        if idx:
            blocks["index"] = idx
    if "rank" in got:
        rk = rank_block([(n, v) for n, v in rows_of(got["rank"], [by], m)], plain(by), unit, fmt)
        if rk:
            blocks["rank"] = rk
            lead = fetch([{"metrics": [m], "by": [per], "filters": {**filters, by: [rk["leader"]["name"]], per: window}}])[0]
            lt = trend_block([(str(mo)[:7], v) for mo, v in rows_of(lead, [per], m)], latest, label, short(rk["leader"]["name"]),
                             unit, fmt)
            if lt:
                blocks["leader_trend"] = lt
    if kind == "why" and explain:
        bridge, mix = bridge_blocks({**explain, "total_before": at.get(explain["before"], explain.get("total_before")),
                                     "total_after": at.get(explain["now"], explain.get("total_after"))}, unit, fmt)
        if bridge:
            blocks["bridge"], blocks["mix"] = bridge, mix
        if "pair" in got and got["pair"]:
            rec = got["pair"]
            cols = rec["columns"]
            rows = {str(r[cols.index(per)])[:7]: r for r in rec.get("shown") or []}
            b, n = explain["before"], explain["now"]
            if b in rows and n in rows:
                val = lambda mo, k: (float(rows[mo][cols.index(k)]) if rows[mo][cols.index(k)] is not None else None)  # noqa: E731
                for u in [c for c in steps["pair"]["metrics"] if re.search(r"per_1_?000$", c)]:
                    for c in [c for c in steps["pair"]["metrics"] if c.startswith("cost_per_")]:
                        r = rect_block((val(b, m), val(n, m)), (val(b, u), val(n, u)), (val(b, c), val(n, c)), (b, n),
                                       (name_of(layer.metrics[u], u), name_of(layer.metrics[c], c)))
                        if r and "rect" not in blocks:
                            blocks["rect"] = r
    if not blocks:
        return None

    if kind == "why" and explain:
        # the computed series, not explain's own totals: the strip and the answer quote the same numbers
        b0 = at.get(explain["before"], explain.get("total_before"))
        a0 = at.get(explain["now"], explain.get("total_after"))
        head = {"before": {"month": explain["before"], "value": b0}, "after": {"month": explain["now"], "value": a0}}
        value, month = a0, explain["now"]
    elif "rank" in blocks:
        value, month, head = blocks["rank"]["leader"]["value"], latest, {"leader": blocks["rank"]["leader"]["name"]}
    else:
        value, month, head = at.get(latest), latest, {}
    return {"kind": kind, "metric": m, "label": label, "unit": unit, "format": fmt, "cell": cell, "filters": filters,
            "month": month, "value": value, **head, "comparisons": comparisons(series, latest) if kind != "why" else [],
            "blocks": blocks}


def year_trend_block(series: list[tuple[str, float]], year: str, label: str, cell: str, unit: str, fmt: str | None,
                     partial: str | None = None) -> dict | None:
    """Every year side by side, the asked year against the one before: the trend block's shape, at year grain (no
    ribbon: there are no months to pair)."""
    at = dict(series)
    if year not in at or at[year] is None:
        return None
    shown = [(y, v) for y, v in series if v is not None]
    now, before = at[year], at.get(str(int(year) - 1))
    where = "" if cell == TOTAL else f" in {cell}"
    if before:
        p = pct(now, before)
        title = (f"{label}{where} held flat from {int(year) - 1}" if abs(p) < 0.005 else
                 f"{label}{where} {'rose' if p > 0 else 'fell'} {abs(p) * 100:.1f}% from {int(year) - 1} to {year}")
    else:
        title = f"{label}{where}, {shown[0][0]} to {shown[-1][0]}"
    if partial:
        title += f" ({year} through {partial})"
    hi, lo = max(shown, key=lambda x: x[1]), min(shown, key=lambda x: x[1])
    return {"series": [{"month": y, "value": v} for y, v in shown], "window": [y for y, _ in shown],
            "now": {"month": year, "value": now},
            "base": {"month": str(int(year) - 1), "value": before} if before is not None else None,
            "high": {"month": hi[0], "value": hi[1]}, "low": {"month": lo[0], "value": lo[1]},
            "title": title, "fused": title, "ribbon": [], "grain": "year"}


def year_table_block(trend: dict) -> dict:
    """The asked year against each earlier one."""
    now = trend["now"]
    rows = [{"label": now["month"], "value": now["value"]}]
    for x in reversed(trend["series"]):
        if x["month"] < now["month"]:
            rows.append({"label": x["month"], "value": x["value"], "pct": pct(now["value"], x["value"]),
                         "basis": "YoY" if int(x["month"]) == int(now["month"]) - 1 else f"vs {x['month']}"})
    return {"rows": rows, "title": f"{now['month']} against earlier years"}


def build_years(kind: str, reading, fetch, *, date_column: str, latest: str, layer, columns: list[str],
                explain: dict | None = None, plain: Callable[[str], str] = lambda c: c.split("[")[-1].rstrip("]")) -> dict | None:
    """The card at year grain, for a question about a year or about years: the asked year (the latest's when none is
    named), every year beside it, and the same blocks as a month's card, cut by that year. A year still under way is
    marked as through its latest month, so a part year is never read as a whole one."""
    m = reading.measure
    meta = layer.metrics.get(m, {})
    label, fmt = name_of(meta, m), meta.get("format")
    unit = unit_of(fmt, f"{label} {m}")
    per = f"{date_column}:year"
    year = str(getattr(reading, "year", "") or latest[:4])
    partial = month_name(latest).split()[0] if year == latest[:4] and latest[5:7] != "12" else None
    filters = dict(reading.filters or {})
    cell = cell_name(filters)
    by = None if reading.by in (None, "none") else reading.by
    steps = {"series": {"metrics": [m], "by": [per], "filters": dict(filters)}}
    if kind == "level":
        col = breakdown_column(columns, set(filters))
        if col:
            steps["breakdown"] = {"metrics": [m], "by": [col], "filters": {**filters, per: int(year)}}
    if kind in ("rank", "rank_movement", "compare_values") and by:
        steps["rank"] = {"metrics": [m], "by": [by], "filters": {**filters, per: int(year)}, "order_by": m}
    names = list(steps)
    got = dict(zip(names, fetch([steps[n] for n in names])))
    series = sorted((str(y)[:4], v) for y, v in rows_of(got.get("series"), [per], m))
    at = dict(series)
    blocks: dict = {}
    trend = year_trend_block(series, year, label, cell, unit, fmt, partial)
    if trend:
        blocks["trend"] = trend
        blocks["table"] = year_table_block(trend)
    if "breakdown" in got and at.get(year):
        col = steps["breakdown"]["by"][0]
        idx = index_block([(n, v) for n, v in rows_of(got["breakdown"], [col], m)], plain(col), at[year], cell, unit, fmt,
                          year_ago=at.get(str(int(year) - 1)))
        if idx:
            blocks["index"] = idx
    if "rank" in got:
        rk = rank_block([(n, v) for n, v in rows_of(got["rank"], [by], m)], plain(by), unit, fmt)
        if rk:
            blocks["rank"] = rk
            lead = fetch([{"metrics": [m], "by": [per], "filters": {**filters, by: [rk["leader"]["name"]]}}])[0]
            lt = year_trend_block(sorted((str(y)[:4], v) for y, v in rows_of(lead, [per], m)), year, label,
                                  short(rk["leader"]["name"]), unit, fmt, partial)
            if lt:
                blocks["leader_trend"] = lt
    if kind == "why" and explain:
        bridge, mix = bridge_blocks({**explain, "total_before": at.get(str(explain["before"])[:4], explain.get("total_before")),
                                     "total_after": at.get(str(explain["now"])[:4], explain.get("total_after"))}, unit, fmt)
        if bridge:
            blocks["bridge"], blocks["mix"] = bridge, mix
    if not blocks:
        return None
    prior = str(int(year) - 1)
    comps = ([{"basis": "YoY", "month": prior, "value": at[prior], "change": at[year] - at[prior], "pct": pct(at[year], at[prior])}]
             if kind != "why" and at.get(year) is not None and at.get(prior) is not None else [])
    if kind == "why" and explain:
        head = {"before": {"month": prior, "value": at.get(prior)}, "after": {"month": year, "value": at.get(year)}}
        value = at.get(year)
    elif "rank" in blocks:
        value, head = blocks["rank"]["leader"]["value"], {"leader": blocks["rank"]["leader"]["name"]}
    else:
        value, head = at.get(year), {}
    return {"kind": kind, "metric": m, "label": label, "unit": unit, "format": fmt, "cell": cell, "filters": filters,
            "month": year, "grain": "year", **({"through": partial} if partial else {}), "value": value, **head,
            "comparisons": comps, "blocks": blocks}


def summary(card: dict) -> str:
    """The card's numbers for the answer writer, so the answer cites what the page draws."""
    if not card:
        return ""
    unit, fmt, lines = card["unit"], card.get("format"), []
    if card.get("grain") == "year":
        lines.append(f"These are yearly figures: name the year ({card['month']}), never a month"
                     + (f"; {card['month']} runs only through {card['through']}, so say it is a part year" if card.get("through") else ""))
    for c in card.get("comparisons") or []:
        lines.append(f"{card['label']} in {card['cell']}, {month_name(c['month'])}: {say(c['value'], unit, fmt)} "
                     f"({say_pct(c['pct'])} {c['basis']} to {month_name(card['month'])})")
    b = card["blocks"]
    if "index" in b:
        top = b["index"]["rows"][0]
        lines.append(f"Highest {b['index']['column']}: {top['name']} at {say(top['value'], unit, fmt)} "
                     f"({top['index']:.1f}x {card['cell']})")
    if "rank" in b:
        rk = b["rank"]
        lines.append(f"{rk['leader']['label']} leads {rk['runner_up']['label']} by {say(rk['runner_up']['gap'], unit, fmt)} "
                     f"(cite this gap; do not recompute it from rounded figures)")
    if "rect" in b:
        e = b["rect"]["effects"]
        lines.append(f"Decomposition of the PMPM change: unit-cost ({b['rect']['cost']['label']}) effect "
                     f"{say(e['price'], 'money')}, utilization ({b['rect']['util']['label']}) effect {say(e['volume'], 'money')}, "
                     f"interaction (both moving together, not mix) {say(e['both'], 'money')}")
    return ("Also computed for the page (cite where useful):\n" + "\n".join(f"- {x}" for x in lines)) if lines else ""
