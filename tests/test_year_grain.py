"""Questions about a year, or about years, are answered at year grain (JEV_SPEC.md "Years", ANSWER_CARD_SPEC.md "Year
grain"), and a measure that does not reach the model's date column is asked by the one it does reach."""

from types import SimpleNamespace as NS

from insurance_context import answer_card as ac
from insurance_context.analyst import Analyst
from insurance_context.bijev import Reading, plan, reading_of_steps, year_meant

D = "Bridge_Date[AsOfMonthEndDate]"
Y = f"{D}:year"


def test_the_year_a_question_means():
    assert year_meant("What was medical PMPM in 2024?", "2025-12") == "2024"
    assert year_meant("PMPM in 2023 against 2024", "2025-12") == "2024"
    assert year_meant("how did we do last year", "2025-09") == "2024"
    assert year_meant("what is the full-year total", "2025-09") == "2025"


def test_a_named_year_and_years_side_by_side_are_planned_at_year_grain():
    r = Reading("q", kind="level", measure="pmpm", period="named_year", year="2024")
    assert plan(r, D, "2025-12")["steps"] == [{"metrics": ["pmpm"], "by": [], "filters": {Y: 2024}, "show": True}]
    r = Reading("q", kind="movement", measure="pmpm", period="by_year")
    assert plan(r, D, "2025-12")["steps"][0] == {"metrics": ["pmpm"], "by": [Y], "filters": {}, "show": True}
    r = Reading("q", kind="rank", measure="pmpm", by="Dim_Account[AccountName]", period="named_year", year="2025")
    s = plan(r, D, "2025-12")["steps"][0]
    assert s["filters"] == {Y: 2025} and s["order_by"] == "pmpm"
    w = plan(Reading("q", kind="why", measure="pmpm", period="named_year", year="2025"), D, "2025-12")["explain"]
    assert (w["period"], w["now"], w["before"]) == (Y, "2025", "2024")


def test_a_planner_step_at_year_grain_reads_as_a_year():
    rd = reading_of_steps([{"metrics": ["pmpm"], "by": [Y], "filters": {}, "show": True}], "2025-12")
    assert rd["period"] == "by_year" and rd["kind"] == "movement"
    rd = reading_of_steps([{"metrics": ["pmpm"], "by": [], "filters": {Y: 2024}, "show": True}], "2025-12")
    assert rd["period"] == "named_year" and rd["year"] == "2024"


def years_fetch(values: dict[str, float], ranks=None):
    def fetch(steps):
        out = []
        for s in steps:
            if s["by"] == [Y]:
                out.append({"columns": [Y, "pmpm"], "shown": [[y, v] for y, v in values.items()]})
            else:
                out.append({"columns": [s["by"][0], "pmpm"], "shown": ranks or []})
        return out
    return fetch


def test_a_year_card_names_the_year_and_compares_it_with_the_year_before():
    layer = NS(metrics={"pmpm": {"label": "Medical PMPM", "format": "\\$#,0"}})
    r = Reading("q", kind="level", measure="pmpm", period="named_year", year="2025")
    card = ac.build("level", r, years_fetch({"2023": 445.9, "2024": 477.9, "2025": 509.4}), date_column=D, latest="2025-12",
                    layer=layer, columns=[])
    assert card["month"] == "2025" and card["grain"] == "year" and card["value"] == 509.4 and "through" not in card
    assert card["comparisons"] == [{"basis": "YoY", "month": "2024", "value": 477.9, "change": 509.4 - 477.9,
                                    "pct": 509.4 / 477.9 - 1}]
    t = card["blocks"]["trend"]
    assert t["title"] == "Medical PMPM rose 6.6% from 2024 to 2025" and t["ribbon"] == [] and t["window"] == ["2023", "2024", "2025"]
    assert [x["label"] for x in card["blocks"]["table"]["rows"]] == ["2025", "2024", "2023"]
    assert "name the year (2025), never a month" in ac.summary(card)


def test_a_year_still_under_way_is_marked_as_a_part_year():
    layer = NS(metrics={"pmpm": {"label": "Medical PMPM", "format": "\\$#,0"}})
    r = Reading("q", kind="movement", measure="pmpm", period="by_year")
    card = ac.build("movement", r, years_fetch({"2024": 477.9, "2025": 380.0}), date_column=D, latest="2025-09",
                    layer=layer, columns=[])
    assert card["through"] == "Sep" and card["blocks"]["trend"]["title"].endswith("(2025 through Sep)")
    assert "part year" in ac.summary(card)


def test_a_measure_that_does_not_reach_the_model_date_column_is_asked_by_its_own():
    a = object.__new__(Analyst)
    cols = {"pmpm": ["Bridge_Date[AsOfMonthEndDate]", "Dim_Account[AccountName]"],
            "hcc": ["Bridge_AnchorDate[AnchorDate]", "Dim_Account[AccountName]"]}
    a.layer = NS(columns_for=lambda ks: [c for k in ks for c in cols[k]], captured=lambda: ["pmpm", "hcc"])
    a.kit = NS(_type=lambda c: "dateTime" if "Date]" in c else "string")
    a.date_column = lambda: "Bridge_Date[AsOfMonthEndDate]"
    assert a.date_for(["pmpm"]) == "Bridge_Date[AsOfMonthEndDate]"
    assert a.date_for(["hcc"]) == "Bridge_AnchorDate[AnchorDate]"
    assert a.other_dates() == {"Bridge_AnchorDate[AnchorDate]": ["hcc"]}


def test_a_question_naming_one_year_is_about_that_year_however_it_was_read():
    from insurance_context.bijev import one_year
    r = Reading("q", kind="level", measure="rx_pmpm", period="by_year", decided=True)
    one_year(r, "What was pharmacy PMPM in 2024?")
    assert (r.period, r.year) == ("named_year", "2024")
    for q in ("Rx PMPM by year since 2023", "PMPM in 2025 vs 2024", "how has it moved from 2023"):
        r = Reading("q", kind="movement", measure="rx_pmpm", period="by_year", decided=True)
        one_year(r, q)
        assert r.period == "by_year", q


def test_a_measure_behind_a_toggle_with_no_default_is_not_among_jevs_options():
    from insurance_context.bijev import askable
    layer = NS(needs=lambda k: {"params": {"toggle": {"default": None}} if k == "switch" else {"pct": {"default": 5}}})
    assert not askable(layer, "switch") and askable(layer, "plain")


def test_the_index_title_reads_the_column_as_words_and_says_the_total_book_once():
    idx = ac.index_block([("Large Group", 100.0), ("Mid-Market", 99.0)], "MarketSegmentCode", 100.0, "the total book",
                         "number", None)
    assert idx["title"] == "Every market segment sits close to the total book level"


def test_where_reads_the_geography_of_the_people_covered_before_a_providers():
    from insurance_context.bijev import geography
    cols = ["Dim_Provider[ProviderState]", "Dim_GroupSection[StateName]", "Dim_Account[StateName]"]
    assert geography(cols) == "Dim_Account[StateName]"
    assert geography(["Member[State]", "Provider[State]"]) == "Member[State]"


def test_the_planner_card_reads_the_last_compute_not_a_refused_first_try():
    from insurance_context.analyst import last_compute
    first, second = [{"metrics": ["a"], "by": ["Bridge_Date[AsOfMonthEndDate"]}], [{"metrics": ["a"], "by": []}]
    assert last_compute([("compute", {"steps": first}), ("explain", {}), ("compute", {"steps": second})]) == second
    assert last_compute([("explain", {})]) == []


def test_a_measure_with_no_format_takes_its_unit_from_its_name():
    assert ac.unit_of(None, "Medical PMPM, net paid total_pmpmnetpaid_medical") == "money"
    assert ac.unit_of(None, "ER visits per 1,000 total_ervisitsperk_medical") == "number"
    assert ac.unit_of(None, "Generic dispense %, allowed Rx total_generic_dispense_pct_pharmacy") == "percent"
    assert ac.unit_of("#,##0", "High-cost claimants") == "number" and ac.unit_of("\\$#,0", "x") == "money"


def test_a_code_column_gives_way_to_its_description():
    cols = ["Dim_MarketSegment[MarketSegmentCode]", "Dim_MarketSegment[MarketSegmentDescription]", "Dim_Account[AccountName]"]
    assert ac.breakdown_column(cols, set()) == "Dim_MarketSegment[MarketSegmentDescription]"
    assert ac.breakdown_column(["Member[Line of Business]"], set()) == "Member[Line of Business]"
