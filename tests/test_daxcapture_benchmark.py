"""TREATAS of a table: the peer-benchmark measures of a large payer model (names masked there, a small model here).
A measure over the benchmark accounts (a table no relationship touches) other than the account in the cell:

    VAR _sel = SELECTEDVALUE(Dim_Account[AccountId]) VAR _list = VALUES(Dim_Benchmark[AccountID])
    VAR _excl = FILTER(_list, Dim_Benchmark[AccountID] <> _sel)
    RETURN CALCULATE(<m>, REMOVEFILTERS(Dim_Account), TREATAS(_excl, Dim_Account[AccountId]))

The numbers are DAX's, worked by hand: a cell with no single account compares the list with BLANK (0) and
excludes none; a filter on Dim_Benchmark (a slicer) narrows the list; REMOVEFILTERS drops the question's
account filter for the measure, but the VAR read it first."""

import duckdb
import pytest

from insurance_context import daxcapture
from insurance_context.bilayer import BILayer, LayerError, Warehouse, build_spec
from insurance_context.pbimodel import Column, Measure, Model, Relationship, Table

BENCH = ("VAR _sel = SELECTEDVALUE(Dim_Account[AccountId]) VAR _list = VALUES(Dim_Benchmark[AccountID]) "
         "VAR _excl = FILTER(_list, Dim_Benchmark[AccountID] <> _sel) "
         "RETURN CALCULATE({m}, REMOVEFILTERS(Dim_Account), TREATAS(_excl, Dim_Account[AccountId]))")
MEASURES = {
    "Paid": "SUM(Fact[Paid])",
    "Members": "SUM(Fact[Members])",
    "Per Member": "DIVIDE([Paid], [Members])",
    "Bench Paid": BENCH.format(m="SUM(Fact[Paid])"),
    "Bench Per Member": BENCH.format(m="[Per Member]"),
    "Bench Avg": BENCH.format(m="AVERAGE(Fact[Paid])"),
    "All Bench": "CALCULATE([Paid], TREATAS(VALUES(Dim_Benchmark[AccountID]), Dim_Account[AccountId]))",
    # FILTER over VALUES(T[C]) iterates that one column: reading another column of T is an error in DAX
    "Other Column": "CALCULATE([Paid], TREATAS(FILTER(VALUES(Dim_Benchmark[AccountID]), "
                    "Dim_Benchmark[BenchmarkGroup] = \"G1\"), Dim_Account[AccountId]))",
    "Related List": "CALCULATE([Paid], TREATAS(VALUES(Dim_Account[AccountId]), Dim_Account[AccountId]))",
}
# accounts 1-5 paid 100..500 with 1..5 members; the benchmark lists 1, 2 (G1) and 3, 4 (G2)
FACT = [(a, a * 100, a) for a in range(1, 6)]


def model() -> Model:
    c = lambda *cs: [Column(n, t, n) for n, t in cs]
    tables = [Table("Fact", c(("AccountId", "int64"), ("Paid", "double"), ("Members", "double")),
                    [Measure(n, e) for n, e in MEASURES.items()], "x", "m"),
              Table("Dim_Account", c(("AccountId", "int64"), ("Name", "string")), source="x", source_kind="m"),
              Table("Dim_Benchmark", c(("AccountID", "int64"), ("BenchmarkGroup", "string")), source="x", source_kind="m")]
    return Model("B", {t.name: t for t in tables}, [Relationship("Fact", "AccountId", "Dim_Account", "AccountId")])


@pytest.fixture()
def layer(tmp_path):
    path = str(tmp_path / "pilot.duckdb")
    con = duckdb.connect(path)
    con.execute("CREATE SCHEMA b")
    con.execute("CREATE TABLE b.fact AS SELECT * FROM (VALUES " + ", ".join(f"({a}, {p}, {n})" for a, p, n in FACT)
                + ") v(AccountId, Paid, Members)")
    con.execute("CREATE TABLE b.dim_account AS SELECT i AS AccountId, 'A' || i AS Name FROM range(1, 6) r(i)")
    con.execute("CREATE TABLE b.dim_benchmark AS SELECT * FROM (VALUES (1, 'G1'), (2, 'G1'), (3, 'G2'), (4, 'G2')) "
                "v(AccountID, BenchmarkGroup)")
    con.close()
    return BILayer(build_spec(model(), "pilot", "b")), Warehouse("local", path)


def value(layer, metric, **kw):
    lay, wh = layer
    return wh.query(lay.compile([metric], **kw))[1][0][-1]


def test_a_peer_benchmark_is_captured_as_a_list_and_the_cells_account(layer):
    out = daxcapture.capture(model())
    f = out["bench_paid"]["filter"][0]
    assert "{Dim_Account[AccountId]} IN {values:Dim_Benchmark[AccountID]}" in f
    sel = f.split("{@")[1].split("}")[0]
    assert "coalesce({@" + sel + "}, 0)" in f  # BLANK compares as 0: a cell with no single account excludes none
    assert out[sel] == {"table": "Dim_Account", "agg": "selected", "expr": "{Dim_Account[AccountId]}", "hidden": True,
                        "of": "bench_paid"}
    assert out["bench_paid"]["context"] == [{"remove": "Dim_Account", "keep": "none"}]


def test_the_benchmark_excludes_the_account_in_the_cell(layer):
    assert value(layer, "bench_paid") == 1000  # no single account: every benchmark account
    assert value(layer, "bench_paid", where={"Dim_Account[AccountId]": 2}) == 800  # 1, 3, 4
    assert value(layer, "bench_paid", where={"Dim_Account[Name]": "A3"}) == 700  # one account named: 1, 2, 4
    assert value(layer, "bench_paid", where={"Dim_Account[AccountId]": 5}) == 1000  # not a benchmark account
    assert value(layer, "bench_paid", where={"Dim_Account[AccountId]": [1, 2]}) == 1000  # two accounts: none is one


def test_a_filter_on_the_benchmark_table_narrows_the_list(layer):
    assert value(layer, "bench_paid", where={"Dim_Benchmark[BenchmarkGroup]": "G2"}) == 700
    assert value(layer, "bench_paid", where={"Dim_Benchmark[BenchmarkGroup]": "G1", "Dim_Account[AccountId]": 1}) == 200
    assert value(layer, "all_bench") == 1000


def test_each_account_row_has_the_benchmark_without_itself(layer):
    lay, wh = layer
    rows = dict(wh.query(lay.compile(["bench_paid"], by=["Dim_Account[Name]"]))[1])
    assert rows == {"A1": 900, "A2": 800, "A3": 700, "A4": 600, "A5": 1000}
    with pytest.raises(LayerError, match="filter by Dim_Benchmark\\[BenchmarkGroup\\] instead of grouping"):
        lay.compile(["bench_paid"], by=["Dim_Benchmark[BenchmarkGroup]"])


def test_a_formula_and_an_average_over_the_benchmark(layer):
    assert value(layer, "bench_per_member", where={"Dim_Account[AccountId]": 2}) == pytest.approx(800 / 8)
    assert value(layer, "bench_avg", where={"Dim_Account[AccountId]": 2}) == pytest.approx(800 / 3)


def test_a_list_of_a_related_table_is_refused_with_the_reason():
    out = daxcapture.capture(model())
    assert out["related_list"]["status"] == "not_captured" and "a table with relationships" in out["related_list"]["why"]
    assert "beyond the column it lists" in out["other_column"]["why"]
