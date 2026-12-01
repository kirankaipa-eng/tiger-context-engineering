"""TREATAS of a list of values, and ISBLANK of an expression, in the shapes a large payer model uses for its
year-slicer growth measures (CAGR, YoY) and its Allowed/Paid toggles (names masked there, a small model here).
The numbers are checked against DAX's rules worked by hand: TREATAS({v}, T[C]) is the filter T[C] = v
(KEEPFILTERS: with the question's filters), and BLANK follows DAX arithmetic (BLANK - 1 is -1, BLANK * x is
BLANK)."""

import duckdb
import pytest

from insurance_context import daxcapture
from insurance_context.bilayer import BILayer, LayerError, Warehouse, build_spec
from insurance_context.pbimodel import Column, Measure, Model, Relationship, Table

CAGR = ("VAR _minYear = CALCULATE(MIN(Dim_MonthYear[Year]), ALLSELECTED(Dim_MonthYear[Year])) "
        "VAR _maxYear = SELECTEDVALUE('ST_MatrixYear'[Year]) VAR _periods = _maxYear - _minYear "
        "VAR _endValue = IF(NOT ISBLANK(_maxYear), CALCULATE([Total], KEEPFILTERS(TREATAS({_maxYear}, Dim_MonthYear[Year])))) "
        "VAR _startValue = IF(NOT ISBLANK(_minYear), CALCULATE([Total], KEEPFILTERS(TREATAS({_minYear}, Dim_MonthYear[Year])))) "
        "RETURN IF(NOT ISBLANK(_startValue) && NOT ISBLANK(_endValue) && _startValue > 0 && _periods > 0, "
        "POWER(DIVIDE(_endValue, _startValue), 1 / _periods) - 1, 0)")
YOY = ("VAR _maxYear = SELECTEDVALUE('ST_MatrixYear'[Year]) VAR _prevYear = _maxYear - 1 "
       "VAR _curr = IF(NOT ISBLANK(_maxYear), CALCULATE([Total], KEEPFILTERS(TREATAS({_maxYear}, Dim_MonthYear[Year])))) "
       "VAR _prev = IF(NOT ISBLANK(_prevYear), CALCULATE([Total], KEEPFILTERS(TREATAS({_prevYear}, Dim_MonthYear[Year])))) "
       "RETURN DIVIDE(_curr - _prev, _prev, 0)")
MEASURES = {
    "Total": "SUM(Fact[Amount])",
    "Members": "SUM(Fact[Members])",
    "In 2024": "CALCULATE([Total], TREATAS({2024}, Dim_MonthYear[Year]))",
    "In 2022 Or 2024": "CALCULATE([Total], TREATAS({2022, 2024}, Dim_MonthYear[Year]))",
    "CAGR": CAGR,
    "YoY": YOY,
    "Per Member": "[Total] * 12 / [Members]",  # a ratio: ISBLANK(CALCULATE([Per Member], ...)) reads its parts
    "CAGR Per Member": CAGR.replace("[Total]", "[Per Member]"),
    "CAGR Caret": CAGR.replace("POWER(DIVIDE(_endValue, _startValue), 1 / _periods) - 1",
                               "DIVIDE(_endValue, _startValue) ^ DIVIDE(1, _periods) - 1"),
    # VAR _t = [toggle] VAR _o = SWITCH(TRUE(), _t = 1, [m1], _t = 2, [m2]) RETURN IF(ISBLANK(_o), 0, _o)
    "Toggle": "SELECTEDVALUE(ST_Toggle[Id])",
    "Picked": "VAR _t = [Toggle] VAR _o = SWITCH(TRUE(), _t = 1, [Total], _t = 2, [Members]) RETURN IF(ISBLANK(_o), 0, _o)",
    "Minus Is Not Blank": "IF(ISBLANK([Total] - 5), 1, 2)",
    "Times Is Blank": "IF(ISBLANK([Total] * 5), 1, 2)",
    "Blank Divide": "IF(ISBLANK(DIVIDE([Total], [Members])), 1, 2)",
    "Blank Divide Alt": "IF(ISBLANK(DIVIDE([Total], [Members] - 15, 7)), 1, 2)",
    "Blank Coalesce": "IF(ISBLANK(COALESCE([Total], 1)), 1, 2)",
    "Peers": "VAR _l = FILTER(VALUES(Peer[MonthId]), Peer[MonthId] <> 1) "
             "RETURN CALCULATE([Total], TREATAS(_l, Dim_MonthYear[MonthId]))",
}
# 36 months: 2022 is months 1-12, 2023 13-24, 2024 25-36. Amount per year: 100, 150, 210.
FACT = [(1, 40, 2), (5, 60, 3), (14, 150, 4), (30, 200, 5), (36, 10, 1)]


def model() -> Model:
    c = lambda *cs: [Column(n, t, n) for n, t in cs]
    fact = Table("Fact", c(("MonthId", "int64"), ("Amount", "double"), ("Members", "double")),
                 [Measure(n, e) for n, e in MEASURES.items()], "x", "m")
    tables = [fact, Table("Dim_MonthYear", c(("MonthId", "int64"), ("Year", "int64")), source="x", source_kind="m"),
              Table("ST_MatrixYear", c(("Year", "int64"),), source="x", source_kind="m"),
              Table("ST_Toggle", c(("Id", "int64"),), source="x", source_kind="m"),
              Table("Peer", c(("MonthId", "int64"),), source="x", source_kind="m")]
    return Model("T", {t.name: t for t in tables}, [Relationship("Fact", "MonthId", "Dim_MonthYear", "MonthId")])


@pytest.fixture()
def layer(tmp_path):
    path = str(tmp_path / "pilot.duckdb")
    con = duckdb.connect(path)
    con.execute("CREATE SCHEMA t")
    con.execute("CREATE TABLE t.fact AS SELECT * FROM (VALUES " + ", ".join(f"({m}, {a}, {n})" for m, a, n in FACT)
                + ") v(MonthId, Amount, Members)")
    con.execute("CREATE TABLE t.dim_monthyear AS SELECT i AS MonthId, 2022 + (i - 1) // 12 AS Year FROM range(1, 37) r(i)")
    con.close()
    return BILayer(build_spec(model(), "pilot", "t")), Warehouse("local", path)


def value(layer, metric, **kw):
    lay, wh = layer
    return wh.query(lay.compile([metric], **kw))[1][0][-1]


def rows(layer, metric, **kw):
    lay, wh = layer
    return {r[0]: r[-1] for r in wh.query(lay.compile([metric], **kw))[1]}


def test_treatas_of_values_is_a_filter_on_the_column(layer):
    out = daxcapture.capture(model())
    assert out["in_2024"]["filter"] == ["({Dim_MonthYear[Year]} = 2024)"]
    assert out["in_2022_or_2024"]["filter"] == ["{Dim_MonthYear[Year]} IN (2022, 2024)"]
    assert value(layer, "in_2024") == 210 and value(layer, "in_2022_or_2024") == 310


def test_a_year_slicer_growth_measure_computes_as_dax_does(layer):
    params = {}
    out = daxcapture.capture(model(), params)
    assert out["cagr"]["status"] == "captured" and out["yoy"]["status"] == "captured"
    assert params["st_matrixyear"]["column"] == "Year" and params["st_matrixyear"]["default"] is None
    # CAGR: from the first year the question selects (here every year: 2022) to the slicer's year
    assert value(layer, "cagr", params={"st_matrixyear": 2024}) == pytest.approx((210 / 100) ** 0.5 - 1)
    assert value(layer, "cagr_caret", params={"st_matrixyear": 2024}) == pytest.approx((210 / 100) ** 0.5 - 1)  # ^
    assert value(layer, "cagr", params={"st_matrixyear": 2024},
                 where={"Dim_MonthYear[Year]": [2023, 2024]}) == pytest.approx(210 / 150 - 1)
    # by year on the rows (the matrix): each row keeps only its own year, so the start or the end is blank: 0
    assert set(rows(layer, "cagr", params={"st_matrixyear": 2024}, by=["Dim_MonthYear[Year]"]).values()) == {0}
    # YoY: the slicer's year against the one before; with the slicer's year 2022 the year before has no rows
    assert value(layer, "yoy", params={"st_matrixyear": 2024}) == pytest.approx(210 / 150 - 1)
    assert value(layer, "yoy", params={"st_matrixyear": 2022}) == 0  # DIVIDE(x - BLANK, BLANK, 0)
    with pytest.raises(LayerError, match="ST_MatrixYear.*no default"):
        value(layer, "cagr")


def test_isblank_of_a_ratio_under_a_filter_reads_its_parts(layer):
    out = daxcapture.capture(model())
    assert out["cagr_per_member"]["status"] == "captured"
    # per member: 2022 is 100 * 12 / 5 = 240, 2024 is 210 * 12 / 6 = 420
    assert value(layer, "cagr_per_member", params={"st_matrixyear": 2024}) == pytest.approx((420 / 240) ** 0.5 - 1)


def test_isblank_follows_dax_arithmetic(layer):
    out = daxcapture.capture(model())
    # IF(ISBLANK(_o), 0, _o): the toggle's measure, 0 when it has no value or the toggle picks none
    assert value(layer, "picked", params={"st_toggle": 1}) == 460 and value(layer, "picked", params={"st_toggle": 2}) == 15
    assert value(layer, "picked", params={"st_toggle": 3}) == 0
    assert value(layer, "picked", params={"st_toggle": 1}, where={"Dim_MonthYear[Year]": 2021}) == 0
    # BLANK - 5 is -5, never blank; BLANK * 5 is blank (no rows in 2021)
    assert "AND FALSE" in out["minus_is_not_blank"]["formula"]
    assert value(layer, "minus_is_not_blank", where={"Dim_MonthYear[Year]": 2021}) == 2
    assert value(layer, "times_is_blank", where={"Dim_MonthYear[Year]": 2021}) == 1
    assert value(layer, "times_is_blank") == 2
    # DIVIDE(a, b): blank when b is 0 or blank (no alternate) or when a is; with an alternate, the alternate's
    assert value(layer, "blank_divide") == 2 and value(layer, "blank_divide", where={"Dim_MonthYear[Year]": 2021}) == 1
    assert value(layer, "blank_divide_alt") == 2  # members - 15 is 0: the alternate 7, not blank


def test_what_is_not_proved_is_refused_with_the_reason():
    out = daxcapture.capture(model())
    assert out["blank_coalesce"]["status"] == "not_captured" and "ISBLANK of COALESCE" in out["blank_coalesce"]["why"]
    # TREATAS of a list from a table no relationship touches: tests/test_daxcapture_benchmark.py has its numbers
    assert out["peers"]["filter"] == ["({Dim_MonthYear[MonthId]} IN {values:Peer[MonthId]}) AND "
                                      "(({Dim_MonthYear[MonthId]} <> 1))"]
