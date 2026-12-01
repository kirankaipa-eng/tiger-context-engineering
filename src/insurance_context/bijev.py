"""Jev decides, the LLM writes: the analyst's fast path (docs/powerbi/JEV_SPEC.md).

    python -m insurance_context.bijev <capture dir> [--model gpt-5.4]     writes <capture>/jev/contract.json
    reader = Reader.load(folder, analyst)                                 None when off, missing or stale
    reading = await reader.read(question)                                 Jev's choices, the rules applied
    steps = plan(reading, analyst)                                        the analyst's steps for it

A question's plan is four choices from known lists (kind, measure, breakdown, period). Jev (TypeSafe's System One
model) answers them with calibrated probabilities in about 0.1 s; the contract it reads is written once per model by
an LLM, checked by code, and calibrated on questions made from the model, so a decision at or above its cut-off was
never wrong there. Below it, or for a follow-up, the question goes to the analyst's planner. Needs `typesafe-sdk`
(the `jev` extra) and TYPESAFE_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import llm

KINDS = {
    "level": "the value of a measure, maybe broken down by something, for one period",
    "rank": "which value of a column has the highest or lowest measure (where, which, top, worst, most)",
    "movement": "how a measure moved or trended over time, or compares periods (up or down, versus, trend)",
    "why": "why a measure changed, or what drove a change (drivers, causes)",
    "definition": "what a measure is made of, means, or how it is calculated",
    "compare_values": "a measure for two or more named values side by side (Texas vs Illinois)",
    "follow_up": "refers to an earlier answer instead of saying the whole question (what about, and for, same for, that one)",
    "other": "small talk, greetings, thanks, or not a question about the data",
}
PERIODS = {
    "latest_month": "the latest month with data (no period said, or 'our', 'current', 'now')",
    "last_vs_prior_month": "last month against the month before (change last month, drop, increase recently)",
    "vs_year_ago": "against the same period a year earlier (versus last year, year over year)",
    "trend_12m": "a trend over the last twelve months (trend, over time, trending)",
    "year_to_date": "this year so far (this year, YTD)",
    "named_year": "one whole calendar year, named or meant (in 2025, for 2024, last year, the full year, annual total)",
    "by_year": "year by year, each year side by side (by year, each year, per year, annually, year over year by year)",
    "all": "all time, or no period applies",
}
CHANGES = {  # what a follow-up changes in the previous answer
    "value": "names one particular value to look at instead: a state, plan, line of business, drug, provider or other "
             "member of a column (what about Texas?, and Medicaid?, for Gold HMO)",
    "measure": "asks for another measure the same way (same for Rx PMPM, and inpatient?)",
    "period": "asks for another period (and a year ago?, last month instead)",
    "breakdown": "asks to split the answer by a different column, naming the column, not a value (by plan instead, "
                 "broken down by age band)",
    "new": "a new question that stands on its own",
    "decline": "declines or closes (no thanks, that's all)",
}
NONE = "none"
PAIR = 0.95  # rank and movement together at least this: "where is it highest, and how has it moved"
_GEOGRAPHY = re.compile(r"\[(State|StateName|State Name|Member State|Region|Geography|Territory|Market)\]$", re.I)
CUTS = [round(0.6 + 0.05 * i, 2) for i in range(8)]  # 0.6 .. 0.95
KIND_MIN = 0.8  # a question of two kinds ("where is it highest, and how has it moved") falls back
MAX_OPTIONS = 250  # Jev's limit per Choice is 255
_TIME_VARIANT = re.compile(r"_(pm|py|yoy|yoy_pct|pct_change|ytd|qtd|mtd|ly|prior|pp|l12m|r12)(_.*)?$")
_SEGMENT = re.compile(r"_(commercial|individual|medicaid|medicare_advantage|fully_insured|self_funded|aso|level_funded|"
                      r"65|under_65|high|low|tx|il|ok|nm|mt)$")
_RETIRED = re.compile(r"^(zz|old|tmp|test|bak)_|_(old|bak|deprecated|backup|tmp|test|v\d+)$")
SERIES = ("trend_12m", "year_to_date", "all", "by_year")  # periods answered as a series (months, or years)
YEARS = ("named_year", "by_year")  # periods answered at year grain
# periods that give a kind the same answer, the first the one used: a single number for "last month" is the latest
# month whether Jev hears "the latest month" or "last month against the one before"; a ranking's movement compares
# with a year earlier whether asked "over the year", "versus last year" or "since January"
PERIOD_ALIKE = {"level": [("latest_month", "last_vs_prior_month")], "rank": [("latest_month", "last_vs_prior_month")],
                "compare_values": [("latest_month", "last_vs_prior_month")],
                "rank_movement": [("vs_year_ago", "trend_12m", "year_to_date")]}
COPY_FAMILY = 5  # a suffix this many measures share is a segment ("_hmo", "_government"), not a measure of its own
_PERIOD_WORDS = re.compile(r"\b(month|months|year|years|ytd|quarter|week|today|yesterday|trend|trending|over time|since|"
                           r"last|prior|previous|ago|recent|recently|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|"
                           r"nov|dec|20\d\d)\b", re.I)
STATES = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
          "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
          "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
          "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
          "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
          "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC",
          "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
          "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX",
          "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
          "wisconsin": "WI", "wyoming": "WY"}


# ------------------------------------------------------------------ the contract

def copies(keys) -> set[str]:
    """Measures that are another measure for one segment: <measure>_<suffix>, where at least COPY_FAMILY measures
    take that suffix (total_pmpm_hmo, rx_pmpm_hmo, ...). "admits_per_1_000" stays: three measures share it."""
    keys = set(keys)
    split = [(b, k[len(b) + 1:], k) for k in keys for b in keys if k != b and k.startswith(b + "_")]
    family: dict[str, set[str]] = {}
    for b, suffix, _ in split:
        family.setdefault(suffix, set()).add(b)
    return {k for _, suffix, k in split if len(family[suffix]) >= COPY_FAMILY}


def geography(columns) -> str | None:
    """The column "where" asks about: a member's state (or region) before a provider's."""
    hits = [c for c in columns if _GEOGRAPHY.search(c)]
    for who in ("member", "dim_member", "account", "dim_account", "group", "dim_group"):  # the people covered, then the employer
        if hit := next((c for c in hits if c.lower().startswith(who)), None):
            return hit
    return next((c for c in hits if "provider" not in c.lower()), hits[0] if hits else None)


def capture_hash(folder: Path) -> str:
    return hashlib.sha256((Path(folder) / "capture.yaml").read_bytes()).hexdigest()[:16]


def askable(layer, key: str) -> bool:
    """A measure Jev may pick: one that answers without a choice nobody made. A measure behind a report toggle with no
    default (Allowed / Net Plan Paid, PMPM / PEPM) is refused unless the question binds it; the planner can, Jev
    cannot, so it is not among Jev's options."""
    try:
        params = layer.needs(key)["params"]
    except Exception:  # noqa: BLE001 - a measure the layer cannot walk is not offered
        return False
    return all(p.get("default") is not None for p in params.values())


def skeleton(analyst) -> dict:
    """The contract's options, from the capture: base measures, the analyst's columns with some of their values."""
    from .bi_agent import describe
    layer = analyst.layer
    shown = {k for k, m in layer.metrics.items() if m.get("status") == "captured" and not m.get("hidden")}
    copy = copies(shown)
    from .binames import name_of  # the name people use (names.yaml), so options and checks read as questions do
    measures = {k: {"label": name_of(layer.metrics[k], k), "power_bi_name": layer.metrics[k].get("label", k),
                    "definition": describe(layer, k)[:300]}
                for k in sorted(shown)
                if k not in copy and not _RETIRED.search(k) and not _TIME_VARIANT.search(k) and not _SEGMENT.search(k)
                and askable(layer, k)}
    headline = [k for k in re.findall(r"^- ([a-z0-9_]+)", analyst.prompt(), re.M) if k in measures]
    columns = {c: {"values": [str(x) for x in (v or [])[:10]]} for c, v in sorted((analyst._values or {}).items())}
    for k in measures:  # the columns each measure can be broken down by (calibration asks only those)
        try:
            reach = {c.split(":")[0] for c in layer.columns_for([k])}
        except Exception:  # noqa: BLE001 - a measure whose rows reach nothing gets none
            reach = set()
        measures[k]["by"] = [c for c in columns if c in reach]
    return {"measures": measures, "columns": columns, "headline": list(dict.fromkeys(headline))}


DESCRIBE = ("You write option descriptions for a classifier that maps a health plan analyst's question to a Power BI "
            "measure or column. For each item write one line (max 25 words): what it means in plain business terms, "
            "then 'Also called:' and the words and phrases people use for it (its label, its power_bi_name when it differs, "
            "synonyms, abbreviations, question words such as 'where' for a geography). Never invent data. Return only a JSON object {key: description} with "
            "exactly the keys given.")


def _json_object(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON object in the reply")
    return json.loads(m.group(0))


def describe_options(sk: dict, model: str, batch: int = 50) -> dict:
    """One line per measure and column, written by the LLM once; checked against the options it was given."""
    from concurrent.futures import ThreadPoolExecutor

    def ask(kind: str, items: dict) -> dict:
        last = None
        for _ in range(3):
            try:
                got = _json_object(llm.complete(f"{kind}:\n{json.dumps(items)}", system=DESCRIBE, model=model, timeout=300))
                return {k: str(v) for k, v in got.items()}
            except Exception as e:  # noqa: BLE001 - the LLM's reply is retried, then the build stops
                last = e
        raise RuntimeError(f"the LLM did not describe {kind.lower()}: {last}")

    keys = list(sk["measures"])
    parts = [{k: sk["measures"][k] for k in keys[i:i + batch]} for i in range(0, len(keys), batch)]
    with ThreadPoolExecutor(8) as pool:
        cols = pool.submit(ask, "Columns (with some of their values)", sk["columns"])
        got = list(pool.map(lambda p: ask("Measures (key: label and definition)", p), parts))
    out = {"columns": cols.result(), "measures": {k: v for p in got for k, v in p.items()}}
    check(sk, out)
    return out


def check(sk: dict, desc: dict) -> None:
    """Every option described, none invented: the LLM may word them, not change them."""
    for part in ("measures", "columns"):
        have, want = set(desc.get(part) or {}), set(sk[part])
        if have - want:
            raise ValueError(f"the descriptions invent {part}: {sorted(have - want)[:5]}")
        if want - have:
            raise ValueError(f"the descriptions leave out {part}: {sorted(want - have)[:5]}")
        if any(not isinstance(v, str) or not v.strip() for v in desc[part].values()):
            raise ValueError(f"an empty description among the {part}")


def _noun(column: str) -> str:
    return re.sub(r"\s+", " ", column.split("[")[-1].rstrip("]")).lower()


def followups(sk: dict, measures: int = 6) -> list[dict]:
    """Follow-up checks: a previous answer (a ranking by the model's geography) and messages that change one thing,
    accept its offer or decline it, each with its answer known by construction."""
    geo = geography(sk["columns"])
    others = [c for c in sk["columns"] if c != geo and len(sk["columns"][c]["values"]) >= 2]
    if not geo or len(sk["columns"][geo]["values"]) < 2:
        return []
    code = sk["columns"][geo]["values"][0]
    name = next((n.title() for n, c in STATES.items() if c == code), code)
    picks = (sk["headline"] or list(sk["measures"]))[:measures]
    out = []
    for i, m in enumerate(picks):
        label, other = sk["measures"][m]["label"], picks[(i + 1) % len(picks)]
        prev = {"question": f"Which {_noun(geo)} has the highest {label}?",
                "reading": {"kind": "rank", "measure": m, "by": geo, "period": "latest_month", "filters": {}},
                "offer": f"Would you like what is driving {label} in {name}?"}
        out += [{"q": f"what about {name}?", "previous": prev, "kind": "level", "measure": m, "by": NONE,
                 "filters": {geo: [code]}},
                {"q": f"same for {sk['measures'][other]['label']}", "previous": prev, "kind": "rank", "measure": other,
                 "by": geo},
                {"q": "yes please", "previous": prev, "kind": "why", "measure": m, "filters": {geo: [code]}},
                {"q": "no thanks, that's all", "previous": prev, "kind": "other"}]
        mine = [c for c in others if c in (sk["measures"][m].get("by") or others)]
        if mine:
            col = mine[i % len(mine)]
            out.append({"q": f"break that down by {_noun(col)} instead", "previous": prev, "kind": "rank", "measure": m,
                        "by": col})
    return out


def calibration_set(sk: dict, model: str | None, measures: int = 12) -> list[dict]:
    """Questions made from the model, each with its answer known by construction; the LLM rewords each in an
    analyst's words, keeping the answer."""
    picks = (sk["headline"] or list(sk["measures"]))[:measures]
    cols = [c for c in sk["columns"] if len(sk["columns"][c]["values"]) >= 2]
    out = []
    for i, m in enumerate(picks):
        mine = [c for c in cols if c in (sk["measures"][m].get("by") or cols)]  # a breakdown the measure has
        label, col = sk["measures"][m]["label"], mine[i % len(mine)] if mine else None
        out += [{"q": f"What is our {label}?", "kind": "level", "measure": m, "by": NONE, "period": "latest_month"},
                {"q": f"Why did {label} change last month?", "kind": "why", "measure": m, "by": NONE,
                 "period": "last_vs_prior_month"},
                {"q": f"How has {label} trended over the last 12 months?", "kind": "movement", "measure": m, "by": NONE,
                 "period": "trend_12m"},
                {"q": f"What is {label} made of?", "kind": "definition", "measure": m},
                {"q": f"What was {label} last year?", "kind": "level", "measure": m, "by": NONE, "period": "named_year"},
                {"q": f"Show {label} by year", "kind": "movement", "measure": m, "by": NONE, "period": "by_year"}]
        if col:
            vals = sk["columns"][col]["values"][:2]
            out += [{"q": f"Which {_noun(col)} has the highest {label}?", "kind": "rank", "measure": m, "by": col,
                     "period": "latest_month"},
                    {"q": f"Compare {label} for {vals[0]} and {vals[1]}", "kind": "compare_values", "measure": m,
                     "by": col, "period": "latest_month"}]
        geo = geography(sk["columns"])
        if geo:
            out += [{"q": f"Where is {label} highest?", "kind": "rank", "measure": m, "by": geo, "period": "latest_month"},
                    {"q": f"Where is {label} highest, and how has it moved?", "kind": "rank_movement", "measure": m,
                     "by": geo}]
    out += [{"q": q, "kind": "other"} for q in ("thanks", "hello there", "that's great, thank you")]
    out += followups(sk)
    if model:
        own = [(i, c) for i, c in enumerate(out) if "previous" not in c]  # follow-ups keep their exact words
        prompt = ("Reword each question as a health plan analyst would ask it in chat, keeping exactly its meaning "
                  "(the same measure, breakdown and period). Return only a JSON object {index: question}.\n"
                  + json.dumps({str(i): c["q"] for i, c in own}))
        try:
            got = _json_object(llm.complete(prompt, system="You rewrite questions faithfully.", model=model, timeout=300))
            out += [{**c, "q": str(got[str(i)])} for i, c in own if str(i) in got]
        except Exception as e:  # noqa: BLE001 - the templates alone still calibrate
            print(f"[jev] rewording skipped: {e}", file=sys.stderr)
    return out


# ------------------------------------------------------------------ reading a question

@dataclass
class Reading:
    question: str
    kind: str = ""
    measure: str = ""
    by: str = NONE
    period: str = "latest_month"
    filters: dict = field(default_factory=dict)
    probs: dict = field(default_factory=dict)  # decision -> (choice, p)
    decided: bool = False
    why: str = ""  # why it falls back
    ms: int = 0
    confidence: float = 0.0  # the lowest probability among the decisions the reading rests on
    via: str = ""  # "offer" (accepted the last offer) or "follow-up: <change>"
    year: str = ""  # the year a named_year reading means ("2025")

    def plain(self) -> dict:
        return {"kind": self.kind, "measure": self.measure, "by": self.by, "period": self.period, "filters": self.filters,
                **({"year": self.year} if self.year else {})}

    def said(self, labels: dict) -> str:
        parts = [labels.get(self.measure, self.measure)] if self.measure else []
        if self.by != NONE:
            parts.append(f"by {self.by}")
        if self.filters:
            parts.append(", ".join(f"{c} = {v}" for c, v in self.filters.items()))
        parts.append(f"year {self.year}" if self.period == "named_year" and self.year else self.period.replace("_", " "))
        lead = f"{self.via}, " if self.via else ""
        return f"{lead}{self.kind}: " + ", ".join(parts) + f" (Jev {self.confidence:.2f})"


def _words(t: str) -> set[str]:
    w = set(re.findall(r"[a-z0-9]+", t.lower().replace("1,000", "1000").replace("1_000", "1000")))
    syn = {"pharmacy": "rx", "drug": "rx", "scripts": "script", "er": "emergency", "admissions": "admits"}
    return w | {syn[x] for x in w if x in syn}


class Reader:
    """Jev over a model's contract."""

    def __init__(self, contract: dict, values: dict | None = None):
        self.c, self.values = contract, values or {}
        self.cut = float(contract["cutoff"])
        self.geography = contract.get("geography") or geography(contract["descriptions"]["columns"])

    @classmethod
    def load(cls, folder: str | Path, analyst=None) -> Reader | None:
        """The reader when ANALYST_PLANNER=jev and the contract is there, enabled and fresh, else None."""
        if os.environ.get("ANALYST_PLANNER", "").lower() != "jev":
            return None
        path = Path(folder) / "jev" / "contract.json"
        if not path.exists():
            logging.getLogger("ctx.jev").warning(f"no contract at {path}: the planner answers")
            return None
        c = json.loads(path.read_text(encoding="utf-8"))
        if not c.get("enabled"):
            logging.getLogger("ctx.jev").warning("the contract is not enabled (no cut-off decides enough): the planner answers")
            return None
        if c.get("capture") != capture_hash(Path(folder)):
            logging.getLogger("ctx.jev").warning("the contract is stale (the capture changed): the planner answers")
            return None
        return cls(c, getattr(analyst, "_values", None) or {})

    def questions(self, q: str, previous: dict | None = None) -> dict:
        from typesafe_sdk import Choice, Noul
        d = self.c["descriptions"]
        qw = _words(q)
        score = {k: len(qw & (_words(k) | _words(t))) for k, t in d["measures"].items()}
        picked = [k for k, s in sorted(score.items(), key=lambda x: (-x[1], len(x[0]))) if s > 0][:150]
        keep = list(dict.fromkeys(picked + self.c["headline"]))[:MAX_OPTIONS]
        cols = {k: d["columns"][k] for k in d["columns"]} | {NONE: "no breakdown: one number, or only over time"}
        return {"kind": Choice(instructions="What kind of question is this?", criteria=KINDS),
                "measure": Choice(instructions="Which measure is the question about?",
                                  criteria={k: d["measures"][k] for k in keep}),
                "by": Choice(instructions="Which column does the question break the measure down by, if any? A named "
                                          "value (Texas, Medicaid) is a filter, not a breakdown.", criteria=cols),
                "period": Choice(instructions="Which period does the question mean?", criteria=PERIODS),
                "asks_where": Noul(instructions="Does the question ask where something is: which place or geography?",
                                   criteria={"true": "It asks where (which state, region, place, location).",
                                             "false": "It asks about something else, or names the place itself."}),
                "asks_change": Noul(instructions="Does the question (also) ask how the measure moved or changed over time?",
                                    criteria={"true": "It asks how it moved, changed, trended, grew or fell, or compares to an "
                                                      "earlier period, alone or beside another ask.",
                                              "false": "It asks only for a value, a ranking or a definition, with no change "
                                                       "over time."})} | self._follow(previous)

    def _follow(self, previous: dict | None) -> dict:
        """With a previous answer: what the message changes in it, and whether it accepts the offer it made."""
        from typesafe_sdk import Choice, Noul
        if not previous:
            return {}
        out = {"change": Choice(instructions="Against the previous answer, what does this message ask for?", criteria=CHANGES)}
        if previous.get("offer"):
            out["accepts_offer"] = Noul(instructions="Does the message accept the offer the previous answer made?",
                                        criteria={"true": "It says yes, sure, please, go ahead, or asks for what was offered.",
                                                  "false": "It declines, or asks for something else."})
        return out

    async def ask(self, q: str, client=None, previous: dict | None = None) -> dict:
        """Jev's probabilities: {decision: {option: p}}; with a previous answer, also what the message changes."""
        from typesafe_sdk import AsyncTypeSafeClient
        client = client or AsyncTypeSafeClient()
        state = {"question": q, "latest_month_with_data": self.c.get("latest", "")}
        if previous:  # read twice at once: alone (a complete question is read as if it came first) and with the previous
            alone, follow = await asyncio.gather(self.ask(q, client), self._ask_following(q, client, previous, state))
            return {**alone, "change": follow["change"], "accepts_offer": follow["accepts_offer"],
                    "follow": {k: follow[k] for k in ("kind", "measure", "by", "period")}}
        r = await client.system_one(state, self.questions(q, None), model=os.environ.get("JEV_MODEL") or None)
        return self._probs(r)

    async def _ask_following(self, q: str, client, previous: dict, state: dict) -> dict:
        """The message read against the previous answer: what it changes, whether it takes the offer."""
        state = dict(state)
        if previous:
            state["previous_answer"] = {k: previous.get(k) for k in ("question", "reading", "offer") if previous.get(k)}
            prev = previous.get("reading") or {}
            cols = [c for c in [prev.get("by"), *(prev.get("filters") or {})] if c and c in self.values]
            if cols:  # the values of the columns the previous answer used: "Texas" is one of them
                state["previous_answer"]["values_of"] = {c: [str(v) for v in self.values[c][:20]] for c in dict.fromkeys(cols)}
        r = await client.system_one(state, self.questions(q, previous), model=os.environ.get("JEV_MODEL") or None)
        out = self._probs(r)
        out.setdefault("accepts_offer", {"true": 0.0})
        return out

    @staticmethod
    def _probs(r) -> dict:
        out = {k: dict(r.answers[k].probabilities) for k in ("kind", "measure", "by", "period")}
        for k in ("asks_where", "asks_change", "accepts_offer"):
            if k in r.answers:
                out[k] = {"true": float(r.answers[k].noul)}
        if "change" in r.answers:
            out["change"] = dict(r.answers["change"].probabilities)
        return out

    def named(self, q: str, prefer: str | None = None, names: tuple = ()) -> dict:
        """Values the question names, matched against the columns' values in code: {column: [values]}. Words that
        match in several columns ("Oklahoma": a member's state, a county of that name; "OK": a member's state and a
        provider's) go to the geography or to `prefer` (the column the previous answer used); otherwise they are left
        out, as unclear."""
        low = f" {q.lower()} "
        for n in names:  # the measure's and the breakdown's own words are not values ("pharmacy paid" names no Status)
            words = [w for w in re.split(r"[^a-z0-9]+", str(n).lower()) if w]
            if words:
                low = re.sub(r"(?<![a-z0-9])" + r"[^a-z0-9]+".join(map(re.escape, words)) + r"(?![a-z0-9])", " ", low)
                for w in words:
                    if w not in ("pmpm", "rate", "per", "of", "the", "and", "1", "000"):
                        low = re.sub(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", " ", low)
        hits: dict[str, list[tuple[str, object]]] = {}  # the words matched -> [(column, value)]
        for col, vals in self.values.items():
            found = []
            for v in vals:
                s = str(v)
                if len(s) >= 2 and re.search(rf"(?<![a-z0-9]){re.escape(s.lower())}(?![a-z0-9])", low):
                    found.append((s.lower(), v))
            if col.endswith("[State]"):
                found += [(name, code) for name, code in STATES.items()
                          if re.search(rf"(?<![a-z]){name}(?![a-z])", low) and code in map(str, vals)]
            if found and len({v for _, v in found}) < len(vals):
                for words, v in found:
                    hits.setdefault(words, []).append((col, v))
        out: dict[str, list] = {}
        for words, where in hits.items():
            cols = list(dict.fromkeys(c for c, _ in where))
            if len(cols) > 1:
                keep = self.geography if self.geography in cols else prefer if prefer in cols else None
                where = [(c, v) for c, v in where if c == keep]
            for c, v in where:
                out.setdefault(c, [])
                if v not in out[c]:
                    out[c].append(v)
        return out

    def names_of(self, measure: str | None, column: str | None) -> tuple:
        """The words of a measure (its key) and of a column (its name): what the question says to name them."""
        out = []
        if measure:
            out.append(measure.replace("_", " "))
        if column and column != NONE:
            out.append(column.split("[")[-1].rstrip("]"))
        return tuple(out)

    def decide(self, q: str, probs: dict, cut: float | None = None, previous: dict | None = None,
               offer_probs: dict | None = None) -> Reading:
        """The rules on Jev's probabilities (docs/powerbi/JEV_SPEC.md, "Per question")."""
        cut = self.cut if cut is None else cut
        if previous and "change" in probs:
            got = self._followed(q, probs, cut, previous, offer_probs)
            if got is not None:
                return got
        probs = {k: v for k, v in probs.items() if k not in ("change", "accepts_offer", "follow")}
        where = float((probs.get("asks_where") or {}).get("true", 0.0))
        change = (probs.get("asks_change") or {}).get("true")  # None: not asked (an older contract's answers)
        probs = {k: v for k, v in probs.items() if k not in ("asks_where", "asks_change")}
        top = {k: max(v.items(), key=lambda x: x[1]) for k, v in probs.items()}
        r = Reading(q, kind=top["kind"][0], probs=top)
        if r.kind in ("follow_up", "other"):
            r.why = f"a {r.kind.replace('_', '-')}: the planner has the conversation"
            return r
        both = probs["kind"].get("rank", 0) + probs["kind"].get("movement", 0)
        if top["kind"][0] in ("rank", "movement") and top["kind"][1] < KIND_MIN and both >= PAIR:
            r.kind, top["kind"] = "rank_movement", ("rank_movement", both)  # two questions in one, both answered
        if r.kind == "rank" and change is not None:  # a ranking that also asks how it moved is both
            if change >= cut:
                r.kind, top["kind"] = "rank_movement", ("rank_movement", min(top["kind"][1] + probs["kind"].get("movement", 0), change))
            elif change > 1 - cut:
                r.why = f"unsure whether it also asks how it moved (Jev {change:.2f})"
                return r
        months_asked = top["period"][0] in SERIES and top["period"][1] >= cut and _PERIOD_WORDS.search(q)
        level_or_series = probs["kind"].get("level", 0) + probs["kind"].get("movement", 0)
        if top["kind"][0] in ("level", "movement") and top["kind"][1] < KIND_MIN and level_or_series >= KIND_MIN \
                and months_asked:  # "Rx PMPM by month this year": a level over many months is a movement
            r.kind, top["kind"] = "movement", ("movement", level_or_series)
        if top["kind"][1] < KIND_MIN:
            r.why = f"the kind of question is unclear ({top['kind'][0]} {top['kind'][1]:.2f})"
            return r
        r.measure = top["measure"][0]
        if r.kind == "definition":  # a definition has no breakdown and no period: only the measure counts
            if top["measure"][1] < cut:
                r.why = f"not sure enough: measure {top['measure'][0]} {top['measure'][1]:.2f} (cut-off {cut})"
                return r
            r.decided, r.confidence = True, round(min(top["kind"][1], top["measure"][1]), 2)
            return r
        r.filters = self.named(q, prefer=top["by"][0] if top["by"][0] != NONE else None,
                               names=self.names_of(r.measure, top["by"][0] if top["by"][1] >= cut else None))
        r.by = top["by"][0] if top["by"][1] >= cut or not r.filters else NONE
        if r.by == NONE and where >= cut and self.geography and self.geography not in r.filters:
            r.by, top["by"] = self.geography, (self.geography, where)  # "where" is the model's geography
        if r.kind == "compare_values":  # the values compared name their column
            several = [c for c, v in r.filters.items() if len(v) >= 2]
            if len(several) == 1:
                r.by = several[0]
        r.period = top["period"][0] if _PERIOD_WORDS.search(q) else "latest_month"
        period_p = top["period"]
        if _PERIOD_WORDS.search(q) and period_p[1] < cut:  # periods that give this kind the same answer count together
            for group in PERIOD_ALIKE.get(r.kind, []):
                p = sum(probs["period"].get(x, 0) for x in group)
                if top["period"][0] in group and p >= cut:
                    r.period, period_p = group[0], (group[0], p)
        if r.kind == "compare_values" and r.by in r.filters:
            r.filters = {c: v for c, v in r.filters.items() if c != r.by} | {r.by: r.filters[r.by]}
        if r.period == "named_year":
            r.year = year_meant(q, self.c.get("latest", ""))
        scored = {"measure": top["measure"]} | ({"by": top["by"]} if r.by != NONE and r.by == top["by"][0] else {}) | \
            ({"by": top["by"]} if r.by == NONE and not r.filters and r.kind not in ("rank", "rank_movement", "compare_values")
             else {}) | ({"period": period_p} if _PERIOD_WORDS.search(q) else {})
        low = [f"{k} {c} {p:.2f}" for k, (c, p) in scored.items() if p < cut]
        if low:
            r.why = f"not sure enough: {', '.join(low)} (cut-off {cut})"
            return r
        if r.kind in ("rank", "rank_movement", "compare_values") and r.by == NONE:
            r.why = f"a {r.kind} question needs a column to break it down by"
            return r
        r.decided = True
        r.confidence = round(min([top["kind"][1], *(p for _, p in scored.values())]), 2)
        return r

    def _followed(self, q: str, probs: dict, cut: float, previous: dict, offer_probs: dict | None) -> Reading | None:
        """A message read against the previous answer, or None when it is a new question (read as any other)."""
        acc = (probs.get("accepts_offer") or {}).get("true")
        if previous.get("offer") and acc is not None and acc >= cut:
            if not offer_probs:
                return Reading(q, why="accepts the offer, which was not read")
            r = self.decide(offer_question(previous["offer"]), offer_probs, cut)
            r.question, r.via = q, "the offer accepted"
            r.confidence = round(min(r.confidence, acc), 2) if r.decided else r.confidence
            return r
        change, p = max(probs["change"].items(), key=lambda x: x[1])
        if change == "new" or p < cut:  # a new question, or unsure what it changes: read it on its own (a follow-up read
            return None                 # on its own is a follow-up, and falls back)
        if change == "decline":
            return Reading(q, kind="other", why="declines or closes: the planner replies")
        prev = previous.get("reading")
        if not prev:
            return Reading(q, kind="follow_up", why="a follow-up to an answer the planner gave (no reading to change)")
        r = Reading(q, kind=prev["kind"], measure=prev["measure"], by=prev["by"], period=prev["period"],
                    filters=dict(prev.get("filters") or {}), via=f"follow-up ({change})")
        follow = probs.get("follow") or probs  # read with the previous answer: what a change names
        top = {k: max(v.items(), key=lambda x: x[1]) for k, v in follow.items() if k in ("measure", "by", "period")}
        used = [p]
        if change == "value":
            named = self.named(q, prefer=next(iter(r.filters), r.by if r.by != NONE else None), names=self.names_of(r.measure, None))
            if not named:
                return None  # the change cannot be applied: read it on its own
            r.filters = {c: v for c, v in r.filters.items() if c not in named} | named
            if r.by in named and r.kind in ("rank", "rank_movement"):
                r.kind, r.by = "level", NONE  # "what about Texas" after a ranking of states: Texas's value
        elif change == "measure":
            (m, pm) = top["measure"]
            if pm < cut:
                return None  # the change cannot be applied: read it on its own
            r.measure, used = m, used + [pm]
        elif change == "period":
            (per, pp) = top["period"]
            if pp < cut or per == "all":
                return None  # the change cannot be applied: read it on its own
            r.period, used = per, used + [pp]
            if r.kind in ("rank", "level") and per in ("vs_year_ago", "last_vs_prior_month", "trend_12m"):
                r.kind = "rank_movement" if r.kind == "rank" else "movement"
        elif change == "breakdown":
            (b, pb) = top["by"]
            if pb < cut or b == NONE:
                return None  # the change cannot be applied: read it on its own
            r.by, used = b, used + [pb]
        r.decided, r.confidence = True, round(min(used), 2)
        return r

    async def read(self, q: str, client=None, previous: dict | None = None) -> Reading:
        t = time.monotonic()
        try:
            probs = await self.ask(q, client, previous)
            offer_probs = None
            if previous and previous.get("offer") and (probs.get("accepts_offer") or {}).get("true", 0) >= 0.5:
                offer_probs = await self.ask(offer_question(previous["offer"]), client)
        except Exception as e:  # noqa: BLE001 - Jev down or refused: the planner answers
            return Reading(q, why=f"Jev did not answer ({type(e).__name__}: {str(e)[:120]})",
                           ms=int((time.monotonic() - t) * 1000))
        r = self.decide(q, probs, previous=previous, offer_probs=offer_probs)
        one_year(r, q)
        r.ms = int((time.monotonic() - t) * 1000)
        return r


_SPAN = re.compile(r"\b(by|each|every|per) year\b|\bannual(ly)?\b|\b(since|from|through|until|between|vs|versus|compared?|against)\b",
                   re.I)


def one_year(r: Reading, q: str) -> None:
    """A decided reading of a question that names one year, and no span of years, is about that year: "What was Rx
    PMPM in 2024?" is 2024's figure, read fresh or as a follow-up that changes only the measure."""
    years = set(re.findall(r"\b((?:19|20)\d\d)\b", q))
    if r.decided and r.kind not in ("definition", "other") and len(years) == 1 and not _SPAN.search(q):
        r.period, r.year = "named_year", years.pop()


def reading_of_steps(steps: list[dict], latest: str | None) -> dict | None:
    """The reading of an answer the planner gave, from the step it showed: what a follow-up can change."""
    if not steps:
        return None
    step = next((x for x in steps if x.get("show")), steps[0])
    if not step.get("metrics"):
        return None
    by = [b for b in step.get("by") or [] if ":" not in b]
    per = [b for b in step.get("by") or [] if ":" in b]
    filters, period, year = {}, "latest_month", ""
    for c, v in (step.get("filters") or {}).items():
        vs = v if isinstance(v, list) else [v]
        if ":" not in c:
            filters[c] = vs
        elif latest and c.endswith(":month"):
            for name in ("last_vs_prior_month", "vs_year_ago", "trend_12m", "year_to_date"):
                if sorted(map(str, vs)) == months(name, latest):
                    period = name
        elif c.endswith(":year"):  # a year asked for: the last one named is the year the answer is about
            period, year = "named_year", str(max(int(str(x)[:4]) for x in vs))
    if any(b.endswith(":year") for b in per) and not year:  # every year side by side
        period = "by_year"
    kind = "rank" if step.get("order_by") else "movement" if per else "level"
    return {"kind": kind, "measure": str(step["metrics"][0]).split(":")[-1], "by": by[0] if by else NONE,
            "period": period, "filters": filters, **({"year": year} if year else {})}


def offer_question(offer: str) -> str:
    """An answer's closing offer as the question it offers: "Would you like what is driving X?" -> "What is driving X?"."""
    q = re.sub(r"^\s*(would you like( me)?( to)?( see| look at| know| dig into| explore)?|shall i( show)?|do you want( to see)?)\s+",
               "", offer.strip(), flags=re.I)
    return (q[:1].upper() + q[1:]) if q else offer


def offer_of(answer: str) -> str | None:
    """The offer an answer closes with (a last sentence asking whether to go on), or None."""
    tail = re.findall(r"[^.!?\n]*\?", answer or "")
    last = tail[-1].strip() if tail else ""
    return last if re.match(r"(would you like|shall i|do you want)", last, re.I) else None


# ------------------------------------------------------------------ the steps

def _month(ym: str, back: int) -> str:
    y, m = int(ym[:4]), int(ym[5:7]) - back
    while m < 1:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}"


def months(period: str, latest: str) -> list[str]:
    if period == "last_vs_prior_month":
        return [_month(latest, 1), latest]
    if period == "vs_year_ago":
        return [_month(latest, 12), latest]
    if period == "trend_12m":  # thirteen months: the last twelve and the same month a year earlier, for year over year
        return [_month(latest, i) for i in range(12, -1, -1)]
    if period == "year_to_date":
        return [f"{latest[:4]}-{m:02d}" for m in range(1, int(latest[5:7]) + 1)]
    if period == "all":
        return []
    return [latest]


def year_meant(q: str, latest: str) -> str:
    """The year a question names ("in 2024"), or means ("last year": the one before the latest), else the latest's."""
    if named := re.findall(r"\b((?:19|20)\d\d)\b", q):
        return named[-1]
    if latest and re.search(r"\b(last|prior|previous) year\b", q, re.I):
        return str(int(latest[:4]) - 1)
    return latest[:4] if latest else ""


def _plan_years(r: Reading, m: str, by: list, f: dict, date_column: str, latest: str) -> dict:
    """The steps at year grain: one year (named_year) or every year side by side (by_year)."""
    per = f"{date_column}:year"
    year = int(r.year or latest[:4])
    one, two = {per: year}, {per: [year - 1, year]}
    every = r.period == "by_year"
    if r.kind == "level" and every or r.kind == "movement":
        return {"steps": [{"metrics": [m], "by": by + [per], "filters": {**f, **({} if every else two)}, "show": True}],
                "explain": None, "describe": None}
    if r.kind == "level":
        return {"steps": [{"metrics": [m], "by": by, "filters": {**f, **one}, "show": True}], "explain": None, "describe": None}
    if r.kind in ("rank", "rank_movement", "compare_values"):
        steps = [{"metrics": [m], "by": by, "filters": {**f, **one}, "show": True,
                  **({"order_by": m, "ascending": False} if r.kind != "compare_values" else {})}]
        if r.kind == "rank_movement":
            steps.append({"metrics": [m], "by": by + [per], "filters": {**f, **two}})
        return {"steps": steps, "explain": None, "describe": None}
    if r.kind == "why":
        return {"steps": [{"metrics": [m], "by": [per], "filters": {**f, **two}, "show": True}],
                "explain": {"metric": m, "period": per, "now": str(year), "before": str(year - 1), "filters": f or None},
                "describe": None}
    raise ValueError(f"no steps for a {r.kind} question")


def plan(r: Reading, date_column: str | None, latest: str | None) -> dict:
    """The steps for a decided reading: {"steps": [...], "explain": {...} | None, "describe": key | None}."""
    m, by, f = r.measure, ([] if r.by == NONE else [r.by]), dict(r.filters)
    if r.kind == "definition":
        return {"steps": [], "explain": None, "describe": m}
    if r.period in YEARS and date_column and latest:
        return _plan_years(r, m, by, f, date_column, latest)
    if not date_column or not latest:
        per, span = None, []
    else:
        per = f"{date_column}:month"
        span = months(r.period, latest)
    one = ({per: span[-1]} if per and span else {})
    if r.kind == "level":
        flt = ({per: span} if per and len(span) > 1 else one)
        return {"steps": [{"metrics": [m], "by": by + ([per] if per and len(span) > 1 else []), "filters": {**f, **flt},
                           "show": True}], "explain": None, "describe": None}
    if r.kind == "rank":
        return {"steps": [{"metrics": [m], "by": by, "filters": {**f, **one}, "order_by": m, "ascending": False,
                           "show": True}], "explain": None, "describe": None}
    if r.kind == "rank_movement":  # where it is highest now, and how each moved against a year earlier
        two = months(r.period if r.period in ("last_vs_prior_month", "vs_year_ago") else "vs_year_ago", latest) \
            if latest else []
        steps = [{"metrics": [m], "by": by, "filters": {**f, **one}, "order_by": m, "ascending": False, "show": True}]
        if per and two:
            steps.append({"metrics": [m], "by": by + [per], "filters": {**f, per: two}})
        return {"steps": steps, "explain": None, "describe": None}
    if r.kind == "compare_values":
        return {"steps": [{"metrics": [m], "by": by, "filters": {**f, **one}, "show": True}], "explain": None,
                "describe": None}
    if r.kind == "movement":
        span = span if len(span) > 1 else (months("last_vs_prior_month", latest) if latest else [])
        return {"steps": [{"metrics": [m], "by": by + ([per] if per else []), "filters": {**f, **({per: span} if per else {})},
                           "show": True}], "explain": None, "describe": None}
    if r.kind == "why":
        two = months(r.period if r.period in ("vs_year_ago", "last_vs_prior_month") else "last_vs_prior_month", latest) \
            if latest else []
        steps = [{"metrics": [m], "by": [per] if per else [], "filters": {**f, **({per: two} if per else {})}, "show": True}]
        explain = {"metric": m, "period": per, "now": two[-1], "before": two[0], "filters": f or None} if per and two else None
        return {"steps": steps, "explain": explain, "describe": None}
    raise ValueError(f"no steps for a {r.kind} question")


# ------------------------------------------------------------------ calibration and the build

async def _answers(reader: Reader, cases: list[dict], client=None, at_once: int = 8) -> list[dict]:
    sem = asyncio.Semaphore(at_once)

    async def one(c):
        async with sem:
            prev = c.get("previous")
            p = await reader.ask(c["q"], client, prev)
            op = await reader.ask(offer_question(prev["offer"]), client) if prev and prev.get("offer") else None
            return p, op
    return await asyncio.gather(*(one(c) for c in cases))


def calibrate(reader: Reader, cases: list[dict], probs: list[dict]) -> dict:
    """The lowest cut-off with no wrong decision, and what each cut-off decides."""
    table = []
    for cut in CUTS:
        decided = wrong = 0
        misses = []
        for c, (p, op) in zip(cases, probs):
            r = reader.decide(c["q"], p, cut, c.get("previous"), op)
            if c["kind"] == "other":
                ok_fallback = not r.decided
                wrong += not ok_fallback
                if not ok_fallback:
                    misses.append(c["q"])
                continue
            if not r.decided:
                continue
            decided += 1
            bad = r.kind != c["kind"] or r.measure != c["measure"] or \
                ("by" in c and c["by"] != NONE and r.by != c["by"] and c["by"] not in r.filters) or \
                ("period" in c and r.period != c["period"]) or \
                ("filters" in c and any(sorted(map(str, r.filters.get(k, []))) != sorted(map(str, v)) for k, v in c["filters"].items()))
            if bad:
                wrong += 1
                misses.append(c["q"])
        table.append({"cutoff": cut, "decided": decided, "of": sum(c["kind"] != "other" for c in cases), "wrong": wrong,
                      "misses": misses[:10]})
    clean = [t for t in table if t["wrong"] == 0]
    best = clean[0] if clean else None
    return {"cutoff": best["cutoff"] if best else None, "coverage": (best["decided"] / best["of"]) if best and best["of"] else 0,
            "table": table}


def build(folder: str | Path, model: str = "gpt-5.4", out: str | Path | None = None) -> dict:
    """Writes <capture>/jev/contract.json: options, the LLM's descriptions (checked), the cut-off from calibration."""
    from . import analyst as analyst_mod
    from .bi_agent import BIToolkit
    from .bilayer import BILayer
    from .biwarehouse import Warehouse
    folder = Path(folder)
    layer = BILayer.load(folder)
    kit = BIToolkit(layer, Warehouse.open(folder, layer))
    a = analyst_mod.Analyst(kit, folder)
    a._ready.wait()
    t = time.monotonic()
    sk = skeleton(a)
    desc = describe_options(sk, model)
    contract = {"format": "jev-contract/1", "model": layer.model, "capture": capture_hash(folder), "llm": model,
                "written": date.today().isoformat(), "latest": a._latest or "", "headline": sk["headline"],
                "geography": geography(sk["columns"]),
                "descriptions": desc, "cutoff": 0.95, "enabled": False}
    cases = calibration_set(sk, model)
    reader = Reader(contract, a._values or {})
    probs = asyncio.run(_answers(reader, cases))
    cal = calibrate(reader, cases, probs)
    contract |= {"cutoff": cal["cutoff"] or 0.95, "coverage": round(cal["coverage"], 3),
                 "enabled": bool(cal["cutoff"]) and cal["coverage"] >= 1 / 3,
                 "calibration": {"questions": len(cases), "table": cal["table"]}}
    body = json.dumps({k: v for k, v in contract.items() if k != "hash"}, sort_keys=True)
    contract["hash"] = hashlib.sha256(body.encode()).hexdigest()[:16]
    path = Path(out) if out else folder / "jev" / "contract.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(contract, indent=1), encoding="utf-8")
    contract["_seconds"] = round(time.monotonic() - t, 1)
    contract["_path"] = str(path)
    return contract


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m insurance_context.bijev", description=__doc__.split("\n")[0])
    ap.add_argument("capture", help="a folder with capture.yaml")
    ap.add_argument("--model", default="gpt-5.4", help="the LLM that writes the descriptions and rewords the checks")
    a = ap.parse_args(argv)
    c = build(a.capture, a.model)
    print(f"{c['model']}: {len(c['descriptions']['measures'])} measures, {len(c['descriptions']['columns'])} columns, "
          f"described by {c['llm']}; cut-off {c['cutoff']}, Jev decides {c.get('coverage', 0):.0%} of "
          f"{c['calibration']['questions']} checks; {'enabled' if c['enabled'] else 'NOT enabled'}; "
          f"{c['_seconds']}s -> {c['_path']}")
    for row in c["calibration"]["table"]:
        print(f"  cut-off {row['cutoff']}: decides {row['decided']}/{row['of']}, wrong {row['wrong']}"
              + (f" ({'; '.join(row['misses'][:3])})" if row["misses"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
