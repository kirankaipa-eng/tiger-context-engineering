"""Every answer gets the card, whichever path answered (ANSWER_CARD_SPEC.md): a planner answer's card is read from the
steps the planner ran, else classified by a structured-output LLM call held to the measures it computed."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1] / "build" / "pbi" / "plains-health"


def planner(tmp_path, monkeypatch, run, reply="{}"):
    """The demo analyst with Jev off: the fake planner awaits `run(tools)`, then answers. LLM calls are recorded."""
    if not (DEMO / "pilot.duckdb").exists():
        pytest.skip("the demo model is not built here")
    from insurance_context import analyst, llm
    from insurance_context.bi_agent import BIToolkit
    from insurance_context.bilayer import BILayer
    from insurance_context.biwarehouse import Warehouse
    for name in ("capture.yaml", "pilot.duckdb", "pilot.duckdb.about"):
        if (DEMO / name).exists():
            shutil.copy(DEMO / name, tmp_path / name)
    monkeypatch.delenv("ANALYST_PLANNER", raising=False)
    calls = []
    monkeypatch.setattr(llm, "complete", lambda prompt, **kw: calls.append((prompt, kw)) or reply)
    layer = BILayer.load(tmp_path)
    kit = BIToolkit(layer, Warehouse.open(tmp_path, layer))
    tools, prompt, wrap = analyst.install(kit, tmp_path)
    by_name = {t.__name__: t for t in tools}

    class Orch:
        _system_prompt, _model_name = prompt, None

        async def stream(self, message, session_id="default", **kw):
            await run(by_name)
            yield json.dumps({"type": "chunk", "data": {"text": "Illinois leads."}}) + "\n"
            yield json.dumps({"type": "result", "data": {"type": "analysis", "answer": "Illinois leads."}}) + "\n"
    return wrap(Orch()), kit, calls


def events(orch, q="Which state has the highest Total PMPM?"):
    async def go():
        return [json.loads(line) async for line in orch.stream(q)]
    return asyncio.run(go())


def test_a_planner_answer_gets_its_card_from_the_step_it_showed(tmp_path, monkeypatch):
    async def run(tools):
        await tools["compute"](steps=[{"metrics": ["total_pmpm"], "by": ["Member[State]"], "order_by": "total_pmpm", "show": True}])
    orch, _, calls = planner(tmp_path, monkeypatch, run)
    evs = events(orch)
    kinds = [e["type"] for e in evs]
    assert kinds.index("pbi_card") < kinds.index("result")  # the card lands with the answer, not after it
    card = next(e["data"] for e in evs if e["type"] == "pbi_card")
    assert card["via"] == "planner steps" and card["kind"] == "rank" and card["metric"] == "total_pmpm"
    assert "rank" in card["blocks"] and not calls  # no LLM call: the steps settled it


def test_with_no_step_to_read_a_structured_classifier_reads_the_answer(tmp_path, monkeypatch):
    async def run(tools):
        return None  # the planner answered from what it knew
    reply = json.dumps({"kind": "level", "measure": "total_pmpm", "by": "none", "period": "latest_month",
                        "filters": [{"column": "Member[State]", "values": ["TX", "Atlantis"]}]})
    orch, _, calls = planner(tmp_path, monkeypatch, run, reply)
    card = next(e["data"] for e in events(orch, "What's Total PMPM in Texas?") if e["type"] == "pbi_card")
    assert card["via"] == "classifier" and card["kind"] == "level" and card["filters"] == {"Member[State]": ["TX"]}  # Atlantis dropped
    schema = calls[0][1]["schema"]
    assert schema["properties"]["kind"]["enum"][-1] == "none" and "total_pmpm" in schema["properties"]["measure"]["enum"]


def test_a_classifier_reply_outside_the_options_draws_no_card_and_the_answer_still_arrives(tmp_path, monkeypatch):
    async def run(tools):
        return None
    reply = json.dumps({"kind": "level", "measure": "not_a_measure", "by": "none", "period": "latest_month", "filters": []})
    orch, _, calls = planner(tmp_path, monkeypatch, run, reply)
    evs = events(orch)
    assert calls and not any(e["type"] == "pbi_card" for e in evs) and evs[-1]["type"] == "result"
