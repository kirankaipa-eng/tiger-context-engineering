"""The answer card (insurance_context.answer_card): every title is a finding its own numbers state."""

from types import SimpleNamespace as NS

import pytest

from insurance_context import answer_card as ac

MONEY = "\\$#,0;-\\$#,0;\\$#,0"


def months(latest: str, n: int) -> list[str]:
    return [ac.back(latest, i) for i in range(n - 1, -1, -1)]


def test_figures_are_said_as_an_actuary_says_them():
    assert ac.say(952.0349, "money") == "$952.03" and ac.say(16746, "money") == "$16,746"
    assert ac.say(934_012, "money") == "$934.0K" and ac.say(1_250_000, "money") == "$1.2M"
    assert ac.say(0.1683, "percent") == "16.8%" and ac.say(155.1, "number", "#,0.0") == "155.1"
    assert ac.say(3820, "number", "#,0") == "3,820" and ac.delta(-0.012, "percent") == "-1.2 pts"
    assert ac.cell_name({"Member[State]": ["TX"]}) == "Texas" and ac.cell_name({}) == "the total book"
    assert ac.cell_name({"Member[Line of Business]": ["Medicaid"], "Member[State]": ["IL"]}) == "Medicaid in Illinois"


def series(values: list[float], latest="2026-09"):
    return list(zip(months(latest, len(values)), values))


def test_a_trend_title_says_the_year_over_year_move():
    flat = [10.0] * 25
    assert ac.trend_block(series(flat), "2026-09", "Rx PMPM", "Texas", "money", None)["title"] == "Rx PMPM in Texas held flat over the year"
    up = [10.0] * 12 + [10.0 + i for i in range(13)]  # Sep '25 10 -> Sep '26 22
    t = ac.trend_block(series(up), "2026-09", "Rx PMPM", "Texas", "money", None)
    assert t["title"] == "Rx PMPM in Texas more than doubled in a year" and t["base"] == {"month": "2025-09", "value": 10.0}
    assert t["high"]["value"] == 22.0 and len(t["window"]) == 13
    assert t["fused"] == "Every month ran above the same month last year, and the gap grew 12-fold"  # gap 1 -> 12
    down = [100.0] * 12 + [100.0 - i for i in range(13)]
    assert ac.trend_block(series(down), "2026-09", "Total PMPM", "the total book", "money", None)["title"] == "Total PMPM fell 12.0% in a year"


def test_the_ribbon_title_counts_months_above_last_year_and_the_gap():
    last = [20.0, 25.0, 22.0, 22.5, 21.0, 19.5, 28.5, 29.5, 33.5, 29.0, 34.0, 30.5]
    this = [33.0, 36.5, 39.0, 42.0, 45.5, 41.5, 50.5, 46.5, 53.0, 65.0, 64.1, 69.23]
    t = ac.trend_block(series([0.0] + last + this), "2026-09", "GLP-1 PMPM", "Texas", "money", None)
    assert t["fused"] == "Every month ran above the same month last year, and the gap tripled"  # 13.00 -> 38.73, 2.98x
    mixed = [10.0] * 13 + [9.0, 11.0] * 6
    assert ac.trend_block(series(mixed), "2026-09", "X", "Texas", "money", None)["fused"] == "6 of 12 months ran above the same month last year"


def test_index_rank_bridge_and_mix_titles():
    idx = ac.index_block([("Commercial", 139.01), ("Individual", 130.41), ("Medicare Advantage", 46.34), ("Medicaid", 17.97)],
                         "Line of Business", 69.23, "Texas", "money", None, year_ago=30.50)
    assert idx["title"] == "Commercial runs at 2.0× the Texas level" and idx["fused"] == "Texas rose $38.73 in a year"
    rk = ac.rank_block([("TX", 913.3), ("IL", 952.0), ("MT", 656.3), ("OK", 892.5)], "State", "money", None)
    assert rk["title"] == "Illinois leads Texas by $38.70 (4.2%)"
    assert rk["fused"] == "Texas and Oklahoma sit within $59.50 of Illinois; Montana is $295.70 back"
    ex = {"total_before": 170.5, "total_after": 216.4, "before": "2025-09", "now": "2026-09",
          "steps": [{"by": "Member[Plan]", "value": "Medicaid MC", "carries": 0.45, "held": 0.04}]}
    bridge, mix = ac.bridge_blocks(ex, "money", None)
    assert bridge["title"] == "Medicaid MC added $20.66 of the $45.90" and bridge["rest"] == pytest.approx(45.9 - 0.45 * 45.9)
    assert mix["title"] == "4.0% of the base, 45.0% of the increase"
    ex["steps"][0]["carries"] = 1.0
    assert ac.bridge_blocks(ex, "money", None)[0]["title"] == "All of the increase came through Medicaid MC"


def test_the_rectangle_splits_the_change_exactly_and_is_drawn_only_for_a_product():
    r = ac.rect_block((170.5, 216.4), (148.0, 155.1), (13824, 16746), ("2025-09", "2026-09"), ("Admits per 1,000", "Cost per Admit"))
    e = r["effects"]
    assert e["price"] + e["volume"] + e["both"] == pytest.approx(155.1 * 16746 / 12000 - 148 * 13824 / 12000)
    assert r["title"] == "Mostly price: cost per admit added $36.04 of the $45.95"
    assert r["fused"] == "The rectangle grew upward: price, not volume"
    assert ac.rect_block((170.5, 250.0), (148.0, 155.1), (13824, 16746), ("a", "b"), ("u", "c")) is None  # not their product


def test_a_card_is_built_from_the_rows_the_engine_returns():
    layer = NS(metrics={"glp_1_pmpm": {"label": "GLP-1 PMPM", "format": MONEY}})
    per, latest = "Calendar[Date]:month", "2026-09"
    vals = dict(zip(months(latest, 25), [20.0 + i for i in range(25)]))
    asked = []

    def fetch(steps):
        asked.extend(steps)
        out = []
        for s in steps:
            if s["by"] == [per]:
                out.append({"columns": [per, "glp_1_pmpm"], "shown": [[m, vals[m]] for m in s["filters"][per]]})
            else:
                out.append({"columns": ["Member[Line of Business]", "glp_1_pmpm"], "shown": [["Commercial", 88.0], ["Medicaid", 11.0]]})
        return out
    r = NS(measure="glp_1_pmpm", by="none", filters={"Member[State]": ["TX"]})
    card = ac.build("level", r, fetch, date_column="Calendar[Date]", latest=latest, layer=layer,
                    columns=["Member[Line of Business]", "Member[State]"])
    assert card["value"] == 44.0 and card["cell"] == "Texas" and card["unit"] == "money"
    assert [c["basis"] for c in card["comparisons"]] == ["MoM", "YoY"] and card["comparisons"][1]["value"] == 32.0
    assert set(card["blocks"]) == {"trend", "table", "index"}
    assert card["blocks"]["index"]["title"] == "Commercial runs at 2.0× the Texas level"
    assert all(s["filters"]["Member[State]"] == ["TX"] for s in asked)  # every row is the cell's
    assert "Commercial at $88.00" in ac.summary(card)
    assert ac.build("definition", r, fetch, date_column="Calendar[Date]", latest=latest, layer=layer, columns=[]) is None
