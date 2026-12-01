"""Jev decides, the LLM writes (docs/powerbi/JEV_SPEC.md): the contract, the rules, the steps and the fast path.
Jev's answers are fixed probabilities here; the contract's live calibration needs TYPESAFE_API_KEY."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from insurance_context import bijev
from insurance_context.bijev import NONE, Reader, calibrate, check, months, plan

DEMO = Path(__file__).resolve().parents[1] / "build" / "pbi" / "plains-health"
VALUES = {"Member[State]": ["IL", "OK", "TX"], "Member[Line of Business]": ["Commercial", "Medicaid", "Medicare Advantage"],
          "Member[Plan]": ["Gold HMO", "Silver PPO"]}
CONTRACT = {"cutoff": 0.75, "latest": "2026-09", "headline": ["total_pmpm"], "enabled": True, "capture": "x",
            "descriptions": {"measures": {"total_pmpm": "Total PMPM", "rx_pmpm": "Rx PMPM"},
                             "columns": {c: c for c in VALUES}}}


def probs(kind=("level", 0.97), measure=("total_pmpm", 0.95), by=(NONE, 0.95), period=("latest_month", 0.9)):
    def one(top, others):
        k, p = top
        rest = [o for o in others if o != k]
        return {k: p, **{o: (1 - p) / len(rest) for o in rest}}
    return {"kind": one(kind, list(bijev.KINDS)), "measure": one(measure, ["total_pmpm", "rx_pmpm"]),
            "by": one(by, [*VALUES, NONE]), "period": one(period, list(bijev.PERIODS))}


@pytest.fixture
def reader():
    return Reader(CONTRACT, VALUES)


# ------------------------------------------------------------------ the contract

def test_the_descriptions_may_word_the_options_never_change_them():
    sk = {"measures": {"a": {}, "b": {}}, "columns": {"T[C]": {}}}
    check(sk, {"measures": {"a": "x", "b": "y"}, "columns": {"T[C]": "z"}})
    with pytest.raises(ValueError, match="invent measures"):
        check(sk, {"measures": {"a": "x", "b": "y", "c": "w"}, "columns": {"T[C]": "z"}})
    with pytest.raises(ValueError, match="leave out columns"):
        check(sk, {"measures": {"a": "x", "b": "y"}, "columns": {}})
    with pytest.raises(ValueError, match="empty description"):
        check(sk, {"measures": {"a": "x", "b": " "}, "columns": {"T[C]": "z"}})


def test_the_cutoff_is_the_lowest_with_no_wrong_decision(reader):
    cases = [{"q": "What is our Total PMPM?", "kind": "level", "measure": "total_pmpm", "by": NONE, "period": "latest_month"},
             {"q": "Which state has the highest Rx PMPM?", "kind": "rank", "measure": "rx_pmpm", "by": "Member[State]",
              "period": "latest_month"},
             {"q": "thanks", "kind": "other"}]
    ps = [probs(), probs(kind=("rank", 0.99), measure=("total_pmpm", 0.72), by=("Member[State]", 0.9)),  # wrong, at 0.72
          probs(kind=("other", 0.99))]
    cal = calibrate(reader, cases, [(p, None) for p in ps])
    assert cal["cutoff"] == 0.75 and cal["coverage"] == 0.5
    row = {r["cutoff"]: r for r in cal["table"]}
    assert row[0.7]["wrong"] == 1 and row[0.7]["misses"] == ["Which state has the highest Rx PMPM?"] and row[0.75]["wrong"] == 0


def test_the_reader_is_off_missing_disabled_or_stale_unless_all_is_well(tmp_path, monkeypatch):
    (tmp_path / "capture.yaml").write_text("model: x\n")
    monkeypatch.delenv("ANALYST_PLANNER", raising=False)
    assert Reader.load(tmp_path) is None  # off
    monkeypatch.setenv("ANALYST_PLANNER", "jev")
    assert Reader.load(tmp_path) is None  # no contract
    (tmp_path / "jev").mkdir()
    c = {**CONTRACT, "capture": bijev.capture_hash(tmp_path)}
    (tmp_path / "jev" / "contract.json").write_text(json.dumps({**c, "enabled": False}))
    assert Reader.load(tmp_path) is None  # disabled
    (tmp_path / "jev" / "contract.json").write_text(json.dumps(c))
    assert isinstance(Reader.load(tmp_path), Reader)
    (tmp_path / "capture.yaml").write_text("model: y\n")
    assert Reader.load(tmp_path) is None  # stale


# ------------------------------------------------------------------ the rules

def test_a_sure_reading_is_decided(reader):
    r = reader.decide("Why did Total PMPM change last month?", probs(kind=("why", 0.99), period=("last_vs_prior_month", 0.96)))
    assert r.decided and (r.kind, r.measure, r.by, r.period) == ("why", "total_pmpm", NONE, "last_vs_prior_month")


@pytest.mark.parametrize("q,p,why", [
    ("Where is Total PMPM highest, and how has it moved?", probs(kind=("rank", 0.72)), "kind of question is unclear"),
    ("what about Texas?", probs(kind=("follow_up", 0.95)), "follow-up"),
    ("thanks", probs(kind=("other", 0.99)), "other"),
    ("Which drug class costs the most?", probs(kind=("rank", 0.99), measure=("rx_pmpm", 0.43), by=("Member[Plan]", 0.9)),
     "not sure enough: measure"),
    ("Which one is highest on Total PMPM?", probs(kind=("rank", 0.99)), "needs a column"),
])
def test_what_jev_is_not_sure_of_goes_to_the_planner(reader, q, p, why):
    r = reader.decide(q, p)
    assert not r.decided and why in r.why


def test_a_named_value_is_a_filter_and_no_period_words_means_the_latest_month(reader):
    r = reader.decide("What is the Total PMPM for Medicare Advantage in Texas?",
                      probs(by=("Member[Line of Business]", 0.51), period=("all", 0.8)))
    assert r.decided and r.by == NONE and r.period == "latest_month"
    assert r.filters == {"Member[State]": ["TX"], "Member[Line of Business]": ["Medicare Advantage"]}
    c = reader.decide("Compare Total PMPM in Texas and Illinois",
                      probs(kind=("compare_values", 0.99), by=("Member[State]", 0.97)))
    assert c.decided and c.by == "Member[State]" and c.filters == {"Member[State]": ["IL", "TX"]}


# ------------------------------------------------------------------ the steps

def test_each_kind_has_its_steps():
    r = bijev.Reading("q", kind="level", measure="m", by=NONE, period="latest_month", decided=True)
    d = "Calendar[Date]"
    assert plan(r, d, "2026-09")["steps"] == [{"metrics": ["m"], "by": [], "filters": {f"{d}:month": "2026-09"}, "show": True}]
    r.kind, r.by = "rank", "Member[State]"
    assert plan(r, d, "2026-09")["steps"][0] == {"metrics": ["m"], "by": ["Member[State]"], "filters": {f"{d}:month": "2026-09"},
                                                 "order_by": "m", "ascending": False, "show": True}
    r.kind, r.by, r.period = "movement", NONE, "trend_12m"
    s = plan(r, d, "2026-09")["steps"][0]
    assert s["by"] == [f"{d}:month"] and s["filters"][f"{d}:month"] == months("trend_12m", "2026-09") and len(s["filters"][f"{d}:month"]) == 13
    assert months("trend_12m", "2026-09")[0] == "2025-09"  # the same month a year earlier: year over year is there
    r.kind, r.period = "why", "vs_year_ago"
    p = plan(r, d, "2026-09")
    assert p["explain"] == {"metric": "m", "period": f"{d}:month", "now": "2026-09", "before": "2025-09", "filters": None}
    r.kind = "definition"
    assert plan(r, d, "2026-09") == {"steps": [], "explain": None, "describe": "m"}
    assert months("year_to_date", "2026-03") == ["2026-01", "2026-02", "2026-03"] and months("last_vs_prior_month", "2026-01") == ["2025-12", "2026-01"]


# ------------------------------------------------------------------ the fast path, end to end

def fast_orch(tmp_path, monkeypatch):
    """The demo model's analyst with the fast path on, Jev and the LLM faked: (orch, kit, llm calls)."""
    if not (DEMO / "pilot.duckdb").exists():
        pytest.skip("the demo model is not built here")
    from insurance_context import analyst, llm
    from insurance_context.bi_agent import BIToolkit
    from insurance_context.bilayer import BILayer
    from insurance_context.biwarehouse import Warehouse

    for name in ("capture.yaml", "pilot.duckdb", "pilot.duckdb.about"):
        if (DEMO / name).exists():
            shutil.copy(DEMO / name, tmp_path / name)
    (tmp_path / "jev").mkdir()
    (tmp_path / "jev" / "contract.json").write_text(json.dumps({**CONTRACT, "capture": bijev.capture_hash(tmp_path)}))
    monkeypatch.setenv("ANALYST_PLANNER", "jev")
    calls = []
    monkeypatch.setattr(llm, "complete", lambda prompt, **kw: calls.append((prompt, kw)) or "Total PMPM was $500.")

    async def fake_ask(self, q, client=None, previous=None):
        return probs(kind=("rank", 0.99), by=("Member[State]", 0.95))
    monkeypatch.setattr(Reader, "ask", fake_ask)
    layer = BILayer.load(tmp_path)
    kit = BIToolkit(layer, Warehouse.open(tmp_path, layer))
    tools, prompt, wrap = analyst.install(kit, tmp_path)

    class Orch:
        _system_prompt, _model_name = prompt, None

        async def stream(self, message, session_id="default", **kw):  # the planner: must not run
            raise AssertionError("the planner ran")
            yield ""

    return wrap(Orch()), kit, calls


def test_a_decided_question_runs_on_the_fast_path_with_one_llm_call(tmp_path, monkeypatch):
    orch, kit, calls = fast_orch(tmp_path, monkeypatch)

    async def run():
        return [json.loads(line) async for line in orch.stream("Which state has the highest Total PMPM?")]
    events = asyncio.run(run())
    kinds = [e["type"] for e in events]
    assert kinds == ["agent_status", "agent_tool_call", "agent_tool_call", "agent_tool_call", "agent_tool_call", "pbi_card", "chunk",
                     "result"]
    card = events[5]["data"]  # the page's card: the ranking the answer is about, its title stated from its numbers
    assert card["kind"] == "rank" and card["blocks"]["rank"]["leader"]["value"] == max(r["value"] for r in card["blocks"]["rank"]["rows"])
    assert card["blocks"]["rank"]["title"].startswith(card["blocks"]["rank"]["leader"]["label"] + " leads ")
    tools_run = [(e["data"]["tool"], e["data"]["status"]) for e in events if e["type"] == "agent_tool_call"]
    assert tools_run == [("jev", "started"), ("jev", "completed"), ("compute", "started"), ("compute", "completed")]
    assert "R1 ok" in events[4]["data"]["summary"] and events[-1]["data"]["answer"] == "Total PMPM was $500."
    assert len(calls) == 1 and calls[0][1]["model"] == "gpt-5.4" and "Member[State]" in calls[0][0]
    assert "Also computed for the page" in calls[0][0]  # the writer sees the card's comparisons
    assert kit.results[-1]["by"] == ["Member[State]"]  # the page draws what the fast path computed


def test_where_is_the_models_geography_and_a_two_part_question_is_answered_whole(reader):
    p = probs(kind=("rank", 0.68), by=(NONE, 0.68), period=("trend_12m", 0.39))
    p["kind"]["movement"] = 0.31
    p["asks_where"] = {"true": 0.96}
    r = reader.decide("Where is Total PMPM highest, and how has it moved?", p)
    assert r.decided and (r.kind, r.by) == ("rank_movement", "Member[State]")
    steps = plan(r, "Calendar[Date]", "2026-09")["steps"]
    assert steps[0]["by"] == ["Member[State]"] and steps[0]["order_by"] == "total_pmpm"
    assert steps[1] == {"metrics": ["total_pmpm"], "by": ["Member[State]", "Calendar[Date]:month"],
                        "filters": {"Calendar[Date]:month": ["2025-09", "2026-09"]}}
    p["asks_where"] = {"true": 0.4}  # not sure it asks where: no breakdown, so a rank falls back
    assert not reader.decide("Where is Total PMPM highest, and how has it moved?", p).decided
    p2 = probs(kind=("rank", 0.6))
    p2["kind"]["movement"], p2["kind"]["level"] = 0.2, 0.2  # rank and movement do not cover it
    assert "unclear" in reader.decide("Total PMPM?", p2).why


def test_a_ranking_that_also_asks_how_it_moved_is_both_and_unsure_falls_back(reader):
    p = probs(kind=("rank", 0.97), by=("Member[State]", 0.9))
    p["asks_change"] = {"true": 0.96}
    assert reader.decide("Which state is highest on Total PMPM, and how has it changed?", p).kind == "rank_movement"
    p["asks_change"] = {"true": 0.02}
    assert reader.decide("Which state is highest on Total PMPM?", p).kind == "rank"
    p["asks_change"] = {"true": 0.5}
    assert "unsure whether it also asks how it moved" in reader.decide("Which state, Total PMPM?", p).why



PREV = {"question": "Which state has the highest Total PMPM?", "offer": "Would you like what is driving Total PMPM in Illinois?",
        "reading": {"kind": "rank", "measure": "total_pmpm", "by": "Member[State]", "period": "latest_month", "filters": {}}}


def with_change(change, p=0.95, accepts=0.02, **kw):
    out = probs(**kw)
    out["change"] = {k: (p if k == change else (1 - p) / 5) for k in bijev.CHANGES}
    out["accepts_offer"] = {"true": accepts}
    return out


def test_a_follow_up_changes_one_thing_in_the_previous_answer(reader):
    r = reader.decide("what about Texas?", with_change("value"), previous=PREV)
    assert r.decided and (r.kind, r.measure, r.by, r.filters) == ("level", "total_pmpm", NONE, {"Member[State]": ["TX"]})
    assert r.via == "follow-up (value)"
    r = reader.decide("same for Rx PMPM", with_change("measure", measure=("rx_pmpm", 0.97)), previous=PREV)
    assert r.decided and (r.kind, r.measure, r.by) == ("rank", "rx_pmpm", "Member[State]")
    r = reader.decide("break that down by plan instead", with_change("breakdown", by=("Member[Plan]", 0.9)), previous=PREV)
    assert r.decided and r.by == "Member[Plan]"
    r = reader.decide("and a year ago?", with_change("period", period=("vs_year_ago", 0.93)), previous=PREV)
    assert r.decided and (r.kind, r.period) == ("rank_movement", "vs_year_ago")


def test_yes_reads_the_offer_and_no_thanks_or_unsure_goes_to_the_planner(reader):
    offer = probs(kind=("why", 0.99), period=("latest_month", 0.9))
    r = reader.decide("yes", with_change("new", 0.5, accepts=0.97), previous=PREV, offer_probs=offer)
    assert r.decided and (r.kind, r.measure, r.filters) == ("why", "total_pmpm", {"Member[State]": ["IL"]})
    assert r.question == "yes" and r.via == "the offer accepted"
    assert not reader.decide("no thanks", with_change("decline", 0.96), previous=PREV).decided
    unsure = reader.decide("what about last year?", with_change("value", 0.5, kind=("follow_up", 0.9)), previous=PREV)
    assert not unsure.decided and "follow-up" in unsure.why  # unsure what it changes, and read alone a follow-up
    alone = reader.decide("How has Rx PMPM moved over the last 12 months?", with_change("period", 0.59, kind=("movement", 0.99),
                          measure=("rx_pmpm", 0.97), period=("trend_12m", 0.95)), previous=PREV)
    assert alone.decided and (alone.kind, alone.measure, alone.period) == ("movement", "rx_pmpm", "trend_12m")
    assert "planner gave" in reader.decide("what about Texas?", with_change("value"), previous={**PREV, "reading": None}).why
    r = reader.decide("Which plan has the highest Rx PMPM?", with_change("new", 0.97, kind=("rank", 0.99),
                      measure=("rx_pmpm", 0.95), by=("Member[Plan]", 0.9)), previous=PREV)
    assert r.decided and (r.measure, r.by) == ("rx_pmpm", "Member[Plan]") and not r.via  # a new question, read as any


def test_the_offer_becomes_its_question():
    assert bijev.offer_question("Would you like what is driving Total PMPM in Illinois?") == "What is driving Total PMPM in Illinois?"
    assert bijev.offer_of("Illinois is highest at 952.\n\nWould you like what is driving Total PMPM in Illinois?") == \
        "Would you like what is driving Total PMPM in Illinois?"
    assert bijev.offer_of("Illinois is highest at 952.") is None



def test_an_answer_the_planner_gave_still_has_a_reading_to_follow_up_on():
    steps = [{"metrics": ["base:total_pmpm"], "by": ["Member[State]"], "filters": {"Calendar[Date]:month": "2026-09",
              "Member[Plan]": "Gold HMO"}, "order_by": "base:total_pmpm", "show": True},
             {"metrics": ["rx_pmpm"], "by": ["Calendar[Date]:month"], "filters": {"Calendar[Date]:month": ["2025-09", "2026-09"]}}]
    assert bijev.reading_of_steps(steps, "2026-09") == {"kind": "rank", "measure": "total_pmpm", "by": "Member[State]",
                                                        "period": "latest_month", "filters": {"Member[Plan]": ["Gold HMO"]}}
    assert bijev.reading_of_steps([steps[1]], "2026-09") == {"kind": "movement", "measure": "rx_pmpm", "by": NONE,
                                                             "period": "vs_year_ago", "filters": {}}
    assert bijev.reading_of_steps([], "2026-09") is None



def test_a_value_in_two_columns_goes_to_the_geography_or_is_left_out():
    vals = {"Member[State]": ["IL", "OK", "TX"], "Provider[Provider State]": ["IL", "OK"], "Member[Plan]": ["OK Plan", "Gold"]}
    r = Reader({**CONTRACT, "descriptions": {**CONTRACT["descriptions"], "columns": {c: c for c in vals}}}, vals)
    assert r.named("what is driving Rx PMPM in OK?") == {"Member[State]": ["OK"]}
    r2 = Reader({**CONTRACT, "geography": None, "descriptions": {**CONTRACT["descriptions"], "columns": {"A[X]": "", "B[Y]": ""}}},
                {"A[X]": ["Gold", "Silver"], "B[Y]": ["Gold", "Bronze"]})
    assert r2.named("for Gold") == {} and r2.named("for Gold", prefer="B[Y]") == {"B[Y]": ["Gold"]}



def test_the_same_words_in_two_columns_go_to_the_geography():
    vals = {"Member[State]": ["IL", "OK", "TX"], "Member[County]": ["Cook", "Oklahoma", "Harris"], "Member[Plan]": ["HMO", "PPO"]}
    r = Reader({**CONTRACT, "descriptions": {**CONTRACT["descriptions"], "columns": {c: c for c in vals}}}, vals)
    assert r.named("Rx PMPM by plan in Oklahoma") == {"Member[State]": ["OK"]}
    assert r.named("Rx PMPM in Cook for PPO") == {"Member[County]": ["Cook"], "Member[Plan]": ["PPO"]}



def test_a_follow_up_that_cannot_be_applied_is_read_on_its_own(reader):
    p = with_change("value", 0.9, kind=("rank", 0.99), measure=("rx_pmpm", 0.95), by=("Member[State]", 0.9))
    r = reader.decide("Which state has the highest Rx PMPM?", p, previous=PREV)  # "value", but no value named
    assert r.decided and (r.kind, r.measure, r.by) == ("rank", "rx_pmpm", "Member[State]") and not r.via


def test_segment_copies_and_retired_measures_are_not_options():
    keys = ["total_pmpm", "rx_pmpm", "admits", "er_visits", "scripts", "admits_per_1_000", "er_visits_per_1_000",
            "scripts_per_1_000"] + [f"{b}_{s}" for b in ("total_pmpm", "rx_pmpm", "admits", "er_visits", "scripts")
                                    for s in ("hmo", "government")]
    assert bijev.copies(keys) == {k for k in keys if k.endswith(("_hmo", "_government"))}
    assert bijev._RETIRED.search("zz_total_pmpm_old") and not bijev._RETIRED.search("total_pmpm")


def test_a_named_value_settles_the_breakdown_and_compared_values_name_their_column(reader):
    r = reader.decide("What's the readmission rate for Medicare Advantage?", probs(by=(NONE, 0.55)))
    assert r.decided and r.by == NONE and r.filters == {"Member[Line of Business]": ["Medicare Advantage"]}
    c = reader.decide("Compare Rx PMPM in Texas and Oklahoma", probs(kind=("compare_values", 0.95), by=(NONE, 0.54)))
    assert c.decided and c.by == "Member[State]" and sorted(c.filters["Member[State]"]) == ["OK", "TX"]
    assert not reader.decide("What is Total PMPM?", probs(by=(NONE, 0.55))).decided  # no value: a breakdown is unsure


def test_a_definition_needs_only_its_measure(reader):
    r = reader.decide("What does Rx PMPM measure?", probs(kind=("definition", 0.97), measure=("rx_pmpm", 0.9),
                                                          by=(NONE, 0.4), period=("all", 0.3)))
    assert r.decided and (r.kind, r.measure) == ("definition", "rx_pmpm")


def test_periods_that_give_the_same_answer_count_together(reader):
    p = probs(period=("last_vs_prior_month", 0.56))
    p["period"] = {**{x: 0.0 for x in bijev.PERIODS}, "last_vs_prior_month": 0.56, "latest_month": 0.4, "all": 0.04}
    r = reader.decide("What was Total PMPM last month?", p)
    assert r.decided and r.period == "latest_month"
    m = probs(kind=("movement", 0.9))
    m["period"] = dict(p["period"])
    assert not reader.decide("How did Total PMPM move last month?", m).decided  # a movement: they differ


def test_a_level_over_many_months_is_a_movement(reader):
    p = probs(kind=("level", 0.67), period=("year_to_date", 0.9))
    p["kind"] = {**{k: 0.0 for k in bijev.KINDS}, "level": 0.67, "movement": 0.3, "other": 0.03}
    r = reader.decide("Show Rx PMPM by month this year", p)
    assert r.decided and (r.kind, r.period) == ("movement", "year_to_date")


def test_the_measures_and_columns_own_words_are_not_values():
    vals = {"'Medical Claims'[Status]": ["Paid", "Denied"], "'Pharmacy Claims'[Specialty]": ["Specialty", "Non-specialty"],
            "Member[State]": ["OK", "TX"], "Member[Plan]": ["HMO", "PPO"], "Provider[Network Product]": ["HMO", "EPO"]}
    r = Reader({**CONTRACT, "descriptions": {**CONTRACT["descriptions"], "columns": {c: c for c in vals}}}, vals)
    assert r.named("Top drug classes by pharmacy paid in Texas", names=r.names_of("pharmacy_paid", None)) == {"Member[State]": ["TX"]}
    assert r.named("Which provider specialty has the highest denial rate?",
                   names=r.names_of("denial_rate", "Provider[Specialty]")) == {}
    assert r.named("How many claims were denied?", names=r.names_of("claims", None)) == {"'Medical Claims'[Status]": ["Denied"]}


def test_a_message_after_an_answer_is_read_alone_and_against_it_at_once(reader):
    from types import SimpleNamespace as NS

    def answer(top):
        return NS(answers={k: NS(probabilities={top[k]: 0.9}) for k in ("kind", "measure", "by", "period")}
                  | {"change": NS(probabilities={"new": 0.9}), "accepts_offer": NS(noul=0.1)})

    class Client:
        seen = []

        async def system_one(self, state, questions, model=None):
            self.seen.append("previous_answer" in state)
            return answer({"kind": "level" if "previous_answer" in state else "rank", "measure": "rx_pmpm",
                           "by": "Member[State]", "period": "latest_month"})
    p = asyncio.run(reader.ask("Which state has the highest Rx PMPM?", Client(), previous=PREV))
    assert sorted(Client.seen) == [False, True]
    assert max(p["kind"], key=p["kind"].get) == "rank"  # the question's own reading, unmuddied by the previous answer
    assert max(p["follow"]["kind"], key=p["follow"]["kind"].get) == "level" and p["change"] == {"new": 0.9}
    assert not bijev._PERIOD_WORDS.search("Commercial vs Medicare Advantage readmission rate")
