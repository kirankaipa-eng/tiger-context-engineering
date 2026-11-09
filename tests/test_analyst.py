"""The analyst: one loop, a few plain tools, the owner's scope applied and said, the chart the answer is about."""

import asyncio
import json
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[1] / "build" / "pbi" / "plains-health"


@pytest.fixture
def made(tmp_path):
    if not (DEMO / "pilot.duckdb").exists():
        pytest.skip("the demo model is not built here")
    import shutil

    for name in ("capture.yaml", "pilot.duckdb", "pilot.duckdb.about"):
        if (DEMO / name).exists():
            shutil.copy(DEMO / name, tmp_path / name)

    def make(scope: str | None = None):
        from insurance_context import analyst
        from insurance_context.bi_agent import BIToolkit
        from insurance_context.bilayer import BILayer
        from insurance_context.biwarehouse import Warehouse

        if scope:
            (tmp_path / "analysis_default.yaml").write_text(scope)
        layer = BILayer.load(tmp_path)
        kit = BIToolkit(layer, Warehouse.open(tmp_path, layer))
        a = analyst.Analyst(kit, tmp_path)
        a._ready.wait()
        return analyst, kit, a
    return make


def test_a_step_runs_under_the_owners_scope_and_says_so(made):
    _, kit, a = made("filters:\n  Member[Line of Business]: Commercial\n")
    out = a.compute([{"metrics": ["total_pmpm"], "by": ["Member[State]"],
                      "filters": {"Member[Line of Business]": "Medicaid"}}])  # a scope column is the owner's
    assert out.startswith("R1 ok") and "owner's scope: Member[Line of Business] = Commercial" in out
    assert kit.results[-1]["filters"]["Member[Line of Business]"] == "Commercial"


def test_each_step_says_ok_empty_or_refused(made):
    _, _, a = made()
    out = a.compute([{"metrics": ["total_pmpm"]},
                     {"metrics": ["total_pmpm"], "filters": {"Calendar[Date]:year": 1990}},
                     {"metrics": ["no_such_measure"]}])
    assert "R1 ok" in out and "R2 empty" in out and "R3 refused: no_such_measure is not a measure key" in out


def test_an_empty_result_says_which_part_of_the_owners_scope_empties_it(made):
    _, _, a = made("filters:\n  Member[Line of Business]: Medicare Advantage\n")  # no member under 65 in it
    out = a.compute([{"metrics": ["total_pmpm"], "filters": {"Member[Age Band]": "0-17"}}])
    assert out.startswith("R1 empty")
    assert "it has numbers without the owner's Member[Line of Business] = Medicare Advantage" in out


def test_an_empty_result_under_a_scope_of_several_columns_names_the_one(made):
    _, _, a = made("filters:\n  Member[Line of Business]: Medicare Advantage\n  Member[State]: TX\n"
                   "  Member[Funding]: Government\n")
    out = a.compute([{"metrics": ["total_pmpm"], "by": ["Member[Plan]"], "filters": {"Member[Age Band]": "0-17"}}])
    assert out.startswith("R1 empty")
    assert "without the owner's Member[Line of Business] = Medicare Advantage" in out


def test_latest_is_the_last_period_with_a_number_not_the_last_row_of_the_calendar(made, tmp_path):
    import duckdb

    with duckdb.connect(str(tmp_path / "pilot.duckdb")) as db:  # a calendar that runs a year past the data
        db.execute("insert into plains_health.calendar select d from range(timestamp '2026-10-01', timestamp '2027-10-01', "
                   "interval 1 day) t(d)")
    _, _, a = made("filters:\n  Calendar[Date]: latest\n")
    assert str(a.scope()["Calendar[Date]"]).startswith("2026-09")


def test_a_key_written_as_the_catalog_lists_it_is_the_key(made):
    _, kit, a = made()
    out = a.compute([{"metrics": ["base:total_pmpm"], "order_by": "base:total_pmpm", "by": ["Member[State]"]}])
    assert out.startswith("R1 ok") and kit.results[-1]["metrics"] == ["total_pmpm"]


def test_the_step_the_answer_is_about_is_the_one_drawn(made):
    _, kit, a = made()
    a.compute([{"metrics": ["total_pmpm"], "by": ["Member[State]"], "show": True}, {"metrics": ["rx_pmpm"]}])
    assert kit.results[-1]["metrics"] == ["total_pmpm"] and kit.results[-1]["by"] == ["Member[State]"]


def test_the_prompt_holds_what_the_model_needs(made):
    _, _, a = made("filters:\n  Member[Line of Business]: Commercial\n")
    text = a.prompt() + a.facts()
    assert "total_pmpm breaks into medical_pmpm + rx_pmpm" in text and "Member[State]: IL" in text
    assert "Latest month with data: 20" in text and "never add these): Member[Line of Business] = Commercial" in text


def test_a_question_has_a_budget_of_tool_calls(made):
    analyst, kit, a = made()
    tools, _, _ = analyst.install(kit, a.folder)
    values = next(t for t in tools if t.__name__ == "values")
    analyst.TURN.set({"calls": analyst.MAX_CALLS, "start": __import__("time").monotonic(), "n": 0, "tools": []})
    assert asyncio.run(values(None, column="Member[State]")) == analyst.ENOUGH


class Scripted:
    """A chat model that calls compute once, then answers: the shape of most questions."""

    def __new__(cls, steps, answer):
        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.messages import AIMessage, ToolMessage
        from langchain_core.outputs import ChatGeneration, ChatResult

        class Model(BaseChatModel):
            seen: list = []

            @property
            def _llm_type(self):
                return "scripted"

            def bind_tools(self, tools, **kw):
                return self

            def _generate(self, messages, stop=None, run_manager=None, **kw):
                self.seen.append(messages)
                if isinstance(messages[-1], ToolMessage):
                    msg = AIMessage(answer)
                else:
                    msg = AIMessage("", tool_calls=[{"name": "compute", "args": {"steps": steps}, "id": "c1"}])
                return ChatResult(generations=[ChatGeneration(message=msg)])
        return Model()


def test_a_question_is_one_loop_of_model_tools_model(made):
    analyst, kit, a = made()
    from insurance_context.agent_runtime import Orchestrator

    model = Scripted([{"metrics": ["total_pmpm"], "by": ["Member[State]"], "order_by": "total_pmpm", "show": True}],
                     "Illinois has the highest Total PMPM, $952 in September 2026.")
    tools, prompt, wrap = analyst.install(kit, a.folder)
    orch = wrap(Orchestrator(api_key="k", base_url="u", model_name="m", system_prompt=prompt, tools=tools,
                             chat_model=lambda http: model))

    async def go():
        return [json.loads(x) async for x in orch.stream("Where is Total PMPM highest?", session_id="s")]
    lines = asyncio.run(go())
    done = [x for x in lines if x["type"] == "agent_tool_call" and x["data"]["status"] == "completed"]
    assert done[0]["data"]["tool"] == "compute" and done[0]["data"]["summary"].startswith("R1 ok")
    assert lines[-1]["type"] == "result" and "Illinois" in lines[-1]["data"]["answer"]
    assert kit.results[-1]["by"] == ["Member[State]"]
    assert "Latest month with data" in str(model.seen[0][0].content)  # this turn's facts, in its system prompt


def test_each_question_prints_its_trace_and_a_broken_tool_never_ends_the_answer(made, capsys, monkeypatch):
    analyst, kit, a = made()
    from insurance_context.agent_runtime import Orchestrator

    def broken(self, steps):
        raise ValueError("too many values to unpack (expected 1)")
    monkeypatch.setattr(analyst.Analyst, "compute", broken)
    model = Scripted([{"metrics": ["total_pmpm"], "show": True}], "I could not compute Total PMPM.")
    tools, prompt, wrap = analyst.install(kit, a.folder)
    orch = wrap(Orchestrator(api_key="k", base_url="u", model_name="m", system_prompt=prompt, tools=tools,
                             chat_model=lambda http: model))

    async def go():
        return [json.loads(x) async for x in orch.stream("What is Total PMPM?", session_id="t")]
    lines = asyncio.run(go())
    assert lines[-1]["type"] == "result" and "could not" in lines[-1]["data"]["answer"]
    err = capsys.readouterr().err
    assert "[trace] What is Total PMPM?" in err
    assert "refused: compute failed (ValueError: too many values to unpack (expected 1))" in err
    assert "answer       I could not compute Total PMPM." in err
