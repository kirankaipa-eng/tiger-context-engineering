"""Display names for a captured model's measures: what an answer, a card and the planner call a measure, in place of
its Power BI name (Total_PMPMNetPaid_Medical -> "Medical PMPM, net paid").

    names.yaml beside capture.yaml: {key: display name}. Written once by an LLM from each measure's Power BI name,
    definition and Jev's description; owners may edit it. A measure it does not name falls back to `humanize`.

    python -m insurance_context.binames <capture dir> [--model gpt-5.4]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

NAMES = "names.yaml"
BATCH = 80
_ACRONYMS = {"pmpm", "pepm", "pmpy", "hcc", "er", "bh", "rx", "yoy", "cagr", "ytd", "mom", "alos", "mlr", "ip", "op", "ce",
             "ipa", "inn", "oon", "aso", "ppo", "hmo", "epo", "hdhp", "hsa", "drg", "ccsr", "glp", "pcp", "snf", "icd", "ndc"}
_CASE = {"rx": "Rx"}
_WORDS = {"ipa": "inpatient", "out": "outpatient", "prof": "professional", "pct": "%", "netpaid": "net paid",
          "avg": "average", "amt": "amount", "cnt": "count", "mbr": "member", "perk": "per 1,000", "1000": "per 1,000"}


def load(folder: str | Path) -> dict[str, str]:
    path = Path(folder) / NAMES
    if not path.exists():
        return {}
    got = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(k): str(v) for k, v in got.items() if v}


def humanize(label: str) -> str:
    """A Power BI name made readable without an LLM: underscores and joined words split, acronyms kept, the
    'Total' every measure starts with dropped. Total_PMPMNetPaid_Medical -> 'PMPM net paid, medical'."""
    if "_" not in label and not re.search(r"[a-z][A-Z]", label):
        return label  # already written for people ("Total PMPM", "Medical Loss Ratio")
    parts = [p for p in re.split(r"[_\s]+", label.strip()) if p]
    out = []
    for p in parts:
        for w in re.findall(r"[A-Z]{2,}(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|[A-Z]+|\d+", p) or [p]:
            low = w.lower()
            if low == "k" and out and out[-1] == "per":
                out.append("1,000")
                continue
            out.append(_CASE.get(low) or (w.upper() if low in _ACRONYMS else _WORDS.get(low, low)))
    if out and out[0] == "total" and len(out) > 1:
        out = out[1:]
    if len(parts) > 1 and len(out) > 1:  # Total_X_Medical: the last part says which book, after a comma
        tail = [_CASE.get(w.lower()) or (w.upper() if w.lower() in _ACRONYMS else _WORDS.get(w.lower(), w.lower()))
                for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+|\d+", parts[-1])]
        if tail and out[-len(tail):] == tail and len(out) > len(tail):
            out = out[:-len(tail)] + [","] + tail
    text = " ".join(out).replace(" ,", ",")
    return text[:1].upper() + text[1:] if text and not text[:1].isupper() else text


def name_of(meta: dict, key: str) -> str:
    """What to call a measure: its display name, else its Power BI name made readable."""
    return str(meta.get("display") or humanize(str(meta.get("label") or key)))


PROMPT = """You name health plan analytics measures for an actuary's report. For each measure give a short display
name, at most 6 words, in a payer's plain words: what is measured, then its scope ("Medical PMPM, net paid",
"High-cost claimants", "Average medical risk score", "ER visits per 1,000", "Pharmacy PMPM, specialty"). Keep
standard acronyms (PMPM, PEPM, ER, HCC, Rx, YoY, CAGR). Never use underscores, camel case or the word "Total" unless
the measure is a total of several others. Measures that differ must get different names.
Return only a JSON object {key: name}.
"""


def build(folder: str | Path, model: str = "gpt-5.4") -> dict[str, str]:
    from . import llm
    from .bilayer import BILayer
    folder = Path(folder)
    layer = BILayer.load(folder)
    about = {}
    contract = folder / "jev" / "contract.json"
    if contract.exists():
        about = json.loads(contract.read_text(encoding="utf-8")).get("descriptions", {}).get("measures", {})
    keys = [k for k, m in layer.metrics.items() if m.get("status") in ("captured", "presentation") and not m.get("hidden")]
    items = {k: {"power_bi_name": layer.metrics[k].get("label", k), "folder": layer.metrics[k].get("folder"),
                 "about": about.get(k, "")[:200], "dax": str(layer.metrics[k].get("dax") or "")[:200]} for k in keys}
    batches = [dict(list(items.items())[i:i + BATCH]) for i in range(0, len(items), BATCH)]

    def ask(batch):
        try:
            text = llm.complete(PROMPT + json.dumps(batch), system="You name measures precisely.", model=model, timeout=300)
            got = json.loads(text[text.index("{"):text.rindex("}") + 1])
            return {k: str(v).strip() for k, v in got.items() if k in batch and str(v).strip()}
        except Exception as exc:  # noqa: BLE001 - a batch the LLM misses falls back to humanize
            print(f"[names] a batch fell back: {type(exc).__name__}: {exc}", file=sys.stderr)
            return {}
    names: dict[str, str] = {}
    with ThreadPoolExecutor(6) as pool:
        for got in pool.map(ask, batches):
            names |= got
    names |= {k: humanize(items[k]["power_bi_name"]) for k in keys if k not in names}
    body = "# Display names: what answers, cards and the planner call each measure. Edit freely; keys must stay.\n"
    body += yaml.safe_dump(dict(sorted(names.items())), sort_keys=False, allow_unicode=True, width=200)
    (folder / NAMES).write_text(body, encoding="utf-8")
    return names


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m insurance_context.binames", description=__doc__.split("\n")[0])
    ap.add_argument("capture", help="a folder with capture.yaml")
    ap.add_argument("--model", default="gpt-5.4")
    a = ap.parse_args(argv)
    names = build(a.capture, a.model)
    print(f"{len(names)} display names -> {Path(a.capture) / NAMES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
