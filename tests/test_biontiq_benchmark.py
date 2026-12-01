"""The peer-benchmark measures through ontiq (tests/test_daxcapture_benchmark.py has the model and the numbers):
the list and the cell's account are parameters biontiq binds per question."""

import pytest

from insurance_context.bilayer import LayerError

from test_daxcapture_benchmark import layer  # noqa: F401 - the fixture



ONTIQ = __import__("os").environ.get("ONTIQ_BIN")


@pytest.mark.skipif(not (ONTIQ and __import__("pathlib").Path(ONTIQ).exists()), reason="set ONTIQ_BIN to an ontiq binary")
def test_the_benchmark_through_ontiq_answers_as_the_layer(layer, tmp_path):
    from insurance_context.bi_agent import BIToolkit
    from insurance_context.biontiq import OntiqEngine
    from insurance_context.biossie import export

    lay, wh = layer
    folder = __import__("pathlib").Path(wh.target).parent
    export(lay, folder / "ontiq", ontiq=ONTIQ, capture=folder)
    conv = __import__("yaml").safe_load((folder / "ontiq" / "conversion.yaml").read_text())
    assert conv["metrics"]["bench_paid"].get("metric") and conv["computed"] == {
        "list_dim_benchmark_accountid": {"kind": "values", "table": "Dim_Benchmark", "column": "AccountID"},
        "selected_dim_account_accountid": {"kind": "selected", "table": "Dim_Account", "column": "AccountId"}}
    base, kit = BIToolkit(lay, wh), BIToolkit(lay, wh)
    kit.engine = OntiqEngine(folder, lay, wh, ONTIQ)
    for metric in ("bench_paid", "bench_per_member", "bench_avg", "all_bench"):
        for where in ({}, {"Dim_Account[AccountId]": 2}, {"Dim_Account[Name]": "A3"}, {"Dim_Account[AccountId]": 5},
                      {"Dim_Account[AccountId]": [1, 2]}, {"Dim_Benchmark[BenchmarkGroup]": "G2"},
                      {"Dim_Benchmark[BenchmarkGroup]": "G1", "Dim_Account[AccountId]": 1}):
            want, got = base.measure([metric], [], where)[1][0][-1], kit.measure([metric], [], where)
            assert got[2].startswith("-- ontiq request:"), (metric, where)  # ontiq answered
            assert (got[1][0][-1] or 0) == pytest.approx(want or 0), (metric, where)  # BLANK: None or 0
    with pytest.raises(LayerError, match="ask for one Dim_Account at a time"):
        kit.measure(["bench_paid"], ["Dim_Account[Name]"])
