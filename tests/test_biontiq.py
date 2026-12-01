"""ontiq as the analyst's engine (docs/powerbi/ONTIQ_SPEC.md, "Answering through ontiq"): the translation of a
query, and the same answers through both engines. Tests that run ontiq need ONTIQ_BIN."""

import copy
import json
import os
import shutil
from pathlib import Path

import pytest

from insurance_context.bi_agent import BIToolkit
from insurance_context.bilayer import BILayer, LayerError
from insurance_context.biontiq import OntiqEngine
from insurance_context.biossie import export
from insurance_context.bisynth import build
from insurance_context.biwarehouse import Warehouse

from test_metricview import SPEC

ONTIQ = os.environ.get("ONTIQ_BIN")
needs_ontiq = pytest.mark.skipif(not (ONTIQ and Path(ONTIQ).exists()), reason="set ONTIQ_BIN to an ontiq binary")
DEMO = Path(__file__).resolve().parents[1] / "build" / "pbi" / "plains-health"


def _spec():
    spec = copy.deepcopy(SPEC)  # DuckDB reserves the catalog name main
    for t in spec["tables"].values():
        t["table"] = t["table"].replace("main.", "pilot.", 1)
    leaf = {"status": "captured", "table": "Sales", "agg": "sum", "expr": "{Sales[Amount]}"}
    spec["metrics"] |= {  # removals: ALL drops the question's filter on the column, ALLSELECTED keeps it
        "all_types": leaf | {"label": "All Types", "context": [{"remove": "Store[Type]", "keep": "none"}]},
        "selected_types": leaf | {"label": "Selected Types", "context": [{"remove": "Store[Type]", "keep": "filters"}]},
        "external_any_store": leaf | {"label": "External Any Store", "filter": ["({Store[Type]} = 'External')"],
                                      "context": [{"remove": "Store[Store Name]", "keep": "none"}]},
    }
    return spec


@pytest.fixture
def shop(tmp_path):
    """The shop model with synthetic rows and its converted model at <folder>/ontiq."""
    layer = BILayer(_spec())
    build(layer, tmp_path / "pilot.duckdb", rows=1000)
    export(layer, tmp_path / "ontiq", ontiq=ONTIQ, capture=tmp_path)
    return tmp_path, layer


# ------------------------------------------------------------------ the translation (no ontiq run)

@pytest.fixture
def engine(tmp_path):
    layer = BILayer(_spec())
    export(layer, tmp_path / "ontiq")
    wh = Warehouse("local", str(tmp_path / "pilot.duckdb"))
    return OntiqEngine(tmp_path, layer, wh, binary="ontiq")


def test_metrics_and_columns_are_aliased_and_a_rank_is_its_variation(engine):
    req, _ = engine.request(["net_sales", "store_rank", "label"], ["Store[Store Name]", "Calendar[Date]:month"])
    assert req["metrics"] == [{"metric": "net_sales", "alias": "m0"},
                              {"metric": "net_sales", "variation": "rank_store_store_name", "alias": "m1"},
                              {"metric": "net_sales", "alias": "m2"}]  # a display measure asks what it shows
    assert req["dimensions"] == [{"field": "store.store_name", "alias": "d0"},
                                 {"field": "calendar.date", "grain": "month", "alias": "d1"}]


def test_column_filters_and_row_filters_are_context_conditions(engine):
    req, _ = engine.request(["net_sales"], [], {"Store[Type]": "External", "Store[Store Name]": ["North", None],
                                                "Sales[Amount]": 5},
                            row_filters={"Store": "{Store[Type]} <> 'Closed'"})
    assert req["ontiq"]["context_filter"] == ("store.type = 'External' AND (store.store_name IN ('North') OR "
                                              "store.store_name IS NULL) AND sales.amount = 5 AND "
                                              "(store.type <> 'Closed')")


def test_periods_are_a_time_range_and_gaps_are_kept_out(engine):
    req, _ = engine.request(["net_sales_ytd"], ["Calendar[Date]:month"], {"Calendar[Date]:month": ["2024-03", "2024-04"]})
    assert req["ontiq"] == {"time_range": {"field": "calendar.date", "start": "2024-03-01", "end": "2024-05-01"}}
    req, _ = engine.request(["net_sales"], ["Calendar[Date]:month"], {"Calendar[Date]:month": ["2024-06", "2023-06"]})
    assert req["ontiq"] == {"time_range": {"field": "calendar.date", "start": "2023-06-01", "end": "2024-07-01"},
                            "result_filter": "d0 IN (DATE '2023-06-01', DATE '2024-06-01')"}
    req, notes = engine.request(["net_sales_ytd"], [], {"Calendar[Date]:quarter": ["2024-Q1", "2024-Q3"]})
    assert req["ontiq"]["context_filter"] == ("((calendar.date >= DATE '2024-01-01' AND calendar.date < DATE '2024-04-01') "
                                              "OR (calendar.date >= DATE '2024-07-01' AND calendar.date < DATE '2024-10-01'))")
    assert notes == ["Calendar[Date]:quarter is not one run of periods, so windows see only the periods asked"]
    req, _ = engine.request(["net_sales"], [], {"Calendar[Date]:year": 2024})
    assert req["ontiq"]["time_range"] == {"field": "calendar.date", "start": "2024-01-01", "end": "2025-01-01"}


def test_order_top_and_only_the_parameters_a_metric_declares(engine):
    req, _ = engine.request(["discounted", "net_sales"], ["Store[Type]"], top=3, order_by="net_sales", ascending=True,
                            params={"discount": 20})
    assert req["ontiq"] == {"order_by": [{"key": "m1", "desc": False}], "limit": 3, "params": {"discount": 20}}
    req, _ = engine.request(["net_sales"], params={"discount": 20})
    assert "ontiq" not in req  # net_sales declares none: ontiq refuses an unused binding (K2026)


def test_a_filter_on_a_removed_column_goes_where_ontiq_drops_or_keeps_it(engine):
    w = {"Store[Type]": "External"}
    req, _ = engine.request(["all_types"], ["Store[Type]"], w)
    assert req["filter"] == "store.type = 'External'" and "ontiq" not in req  # ALL: the row filter, ignored there
    req, _ = engine.request(["selected_types"], ["Store[Type]"], w)
    assert "filter" not in req and req["ontiq"]["context_filter"] == "store.type = 'External'"  # ALLSELECTED
    req, _ = engine.request(["external_any_store"], [], {"Store[Store Name]": "North"})
    assert req["filter"] == "store.store_name = 'North'"  # removed through a level of detail over a filter metric
    with pytest.raises(LayerError, match="separate steps"):
        engine.request(["all_types", "selected_types"], [], w)
    assert engine.conv["removals"]["selected_types"] == {"keep": "filters", "dimensions": ["store.type"]}


def test_what_ontiq_has_no_form_for_is_named_with_the_reason(engine):
    assert engine.unconverted(["net_sales", "top3", "discount_value"]) == [
        ("top3", engine.conv["metrics"]["top3"]["skipped"]), ("discount_value", "a what-if value, not a measure")]
    with pytest.raises(LayerError, match="top3 has no ontiq form"):
        engine.request(["top3"])


# ------------------------------------------------------------------ the same answers, with ontiq

def _cells(cols, rows, metrics):
    keys = [i for i, c in enumerate(cols) if c not in metrics]
    return {(tuple(str(r[i]) for i in keys), c): float(v or 0) for r in rows for c, v in zip(cols, r) if c in metrics}


WINDOWS = {"net_sales_ytd", "net_sales_pm", "net_sales_py"}
ENGINE = "Computed by ontiq from the converted Power BI model."


def _differ(got: dict, want: dict) -> tuple[list, list]:
    """Cells that differ, less the two known differences on ontiq's side (the spec's "Known differences"):
    ontiq's cumulative in the undated month, and a window cell ontiq leaves out because its group has no rows
    in that period (Power BI takes the periods from the calendar). Returns (unexplained, known)."""
    bad = [k for k in set(got) | set(want) if got.get(k, 0.0) != pytest.approx(want.get(k, 0.0), rel=1e-9, abs=1e-9)]
    known = [k for k in bad if k[1] in WINDOWS and (k[0][-1:] == ("None",) and want.get(k) is None or k not in got)]
    return [k for k in bad if k not in known], known


@needs_ontiq
def test_measure_answers_alike_through_both_engines(shop):
    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    base, kit = BIToolkit(layer, wh), BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    names = [r[0] for r in wh.query('SELECT DISTINCT "store name" FROM shop.store ORDER BY 1')[1]][:2]
    asks = [(m, by, w) for m in (["net_sales"], ["external"], ["share"], ["discounted"], ["net_sales_ytd"],
                                 ["net_sales_pm"], ["net_sales", "external"])
            for by in ([], ["Store[Type]"], ["Calendar[Date]:month"])
            for w in ({}, {"Store[Type]": "External"}, {"Store[Store Name]": names}, {"Calendar[Date]:month": "2024-03"},
                      {"Calendar[Date]:month": ["2024-03", "2024-06"]})]
    asks += [(["store_rank"], ["Store[Store Name]"], {}), (["store_rank"], ["Store[Store Name]"], {"Store[Type]": "External"})]
    alike = both_refuse = beyond = 0
    known, refused = [], []
    for metrics, by, where in asks:
        try:
            want = base.measure(metrics, by, where, limit=1000)
        except Exception:  # noqa: BLE001
            want = None
        try:
            got = kit.measure(metrics, by, where, limit=1000)
        except LayerError as e:
            if want is not None:  # a window over periods that are not one run, not grouped by them
                assert "K2021" in str(e) and "group by Calendar[Date]:month" in str(e), (metrics, by, where, e)
                refused.append((metrics, by, where))
                continue
            both_refuse += 1
            continue
        assert got[0] == (want[0] if want else got[0]) and got[2].startswith("-- ontiq request:") and "SELECT" in got[2]
        assert got[3][:2] == [ENGINE, "Synthetic data, not real rows."]
        if want is None:  # ontiq answers a window under one period that the layer only answers grouped by it
            period = next(d for d in where if ":" in d)
            grouped = base.measure(metrics, [*by, period], where, limit=1000)
            at = [r[:len(by)] + r[len(by) + 1:] for r in grouped[1]]  # the period column taken out
            bad, _ = _differ(_cells(*got[:2], metrics), _cells(got[0], at, metrics))
            assert not bad, (metrics, by, where, bad)
            beyond += 1
            continue
        bad, explained = _differ(_cells(*got[:2], metrics), _cells(*want[:2], metrics))
        assert not bad, f"{metrics} by {by} where {where}: {bad[:3]}"
        if explained:
            known.append((metrics, by, where))
            continue
        alike += 1
    assert alike >= 80 and both_refuse > 0 and beyond == 2
    assert not known  # Power BI semantics on: no difference left on ontiq's side
    assert all(m == ["net_sales_pm"] and isinstance(w["Calendar[Date]:month"], list) for m, _, w in refused)


@needs_ontiq
def test_row_filters_narrow_alike(shop):
    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    rls = {"Store": "{Store[Type]} = 'External'"}
    base, kit = BIToolkit(layer, wh, row_filters=rls), BIToolkit(layer, wh, row_filters=rls)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    for metrics, by in ((["net_sales"], []), (["share"], ["Calendar[Date]:month"]), (["net_sales"], ["Store[Store Name]"])):
        want, got = base.measure(metrics, by), kit.measure(metrics, by)
        assert _cells(*got[:2], metrics) == pytest.approx(_cells(*want[:2], metrics))


@needs_ontiq
def test_a_step_with_an_unconverted_metric_is_the_layers_and_says_so(shop):
    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    kit = BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    cols, _, text, notes = kit.measure(["net_sales", "top3"], ["Store[Store Name]"])
    assert cols == ["Store[Store Name]", "net_sales", "top3"] and text.lstrip().upper().startswith(("WITH", "SELECT"))
    assert notes == [f"Computed by the capture's compiler: top3 has no ontiq form "
                     f"({kit.engine.conv['metrics']['top3']['skipped']}).", "Synthetic data, not real rows."]


@needs_ontiq
def test_the_analyst_answers_alike_on_the_demo_model(tmp_path):
    if not (DEMO / "pilot.duckdb").exists():
        pytest.skip("the demo model is not built here")
    from insurance_context import analyst

    for name in ("capture.yaml", "pilot.duckdb", "pilot.duckdb.about"):
        if (DEMO / name).exists():
            shutil.copy(DEMO / name, tmp_path / name)
    layer = BILayer.load(tmp_path)
    export(layer, tmp_path / "ontiq", ontiq=ONTIQ, capture=tmp_path)
    steps = [{"metrics": ["total_pmpm"], "by": ["Member[State]"]},
             {"metrics": ["total_pmpm"], "filters": {"Member[Line of Business]": "Commercial"}},
             {"metrics": ["total_pmpm"], "by": ["Calendar[Date]:month"], "filters": {"Calendar[Date]:year": 2024}}]
    outs = []
    for engine in (False, True):
        kit = BIToolkit(layer, Warehouse.open(tmp_path, layer))
        kit.engine = OntiqEngine(tmp_path, layer, kit.wh, ONTIQ) if engine else None
        a = analyst.Analyst(kit, tmp_path)
        a._ready.wait()
        outs.append([a._one(s) for s in steps])
    for (text0, rec0), (text1, rec1) in zip(*outs):
        body = lambda t: t.split("\nfootnotes (on screen under the chart): ")  # noqa: E731
        assert body(text1)[0] == body(text0)[0]  # the same rows, written the same way
        assert body(text1)[1] == ENGINE + " Synthetic data, not real rows." and rec1["footnotes"][0] == ENGINE
        assert body(text0)[1] == "Synthetic data, not real rows."  # the demo's rows are generated
        assert json.loads(rec1["sql"].splitlines()[0].split(":", 1)[1])["metrics"] and rec0["sql"].lstrip().upper().startswith(("WITH", "SELECT"))


@needs_ontiq
def test_a_what_if_value_nobody_chose_is_refused_not_assumed(shop):
    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    kit = BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    kit.engine.conv["parameters"]["discount"]["default_assumed"] = True  # as for a slicer with no default
    with pytest.raises(LayerError, match=r"Discount, which the report gives no default: pass params=\{'discount'"):
        kit.measure(["discounted"])
    assert kit.measure(["discounted"], params={"discount": 20})[1]
    assert kit.measure(["net_sales"])[1]  # net_sales reads no parameter


@needs_ontiq
def test_the_pages_compute_answers_through_the_engine(shop, monkeypatch):
    from context_studio import pbi_app

    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    kit = BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    monkeypatch.setattr(pbi_app, "_model", lambda mid: type("M", (), {"kit": lambda self: kit, "layer": layer})())
    out = pbi_app.compute("shop", {"metrics": ["net_sales"], "by": ["Store[Type]"]})
    assert out["sql"].startswith("-- ontiq request:") and out["ms"] is not None and out["footnotes"][0] == ENGINE
    assert out["columns"] == ["Store[Type]", "net_sales"]


@needs_ontiq
def test_removals_answer_alike_under_filters_on_the_removed_column(shop):
    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    base, kit = BIToolkit(layer, wh), BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    names = [r[0] for r in wh.query('SELECT DISTINCT "store name" FROM shop.store ORDER BY 1')[1]][:2]
    alike = 0
    for metrics in (["all_types"], ["selected_types"], ["external_any_store"], ["all_types", "net_sales"]):
        for by in ([], ["Store[Type]"], ["Store[Store Name]"]):
            for where in ({}, {"Store[Type]": "External"}, {"Store[Store Name]": names}):
                want = base.measure(metrics, by, where, limit=1000)
                got = kit.measure(metrics, by, where, limit=1000)
                bad, _ = _differ(_cells(*got[:2], metrics), _cells(*want[:2], metrics))
                if by == ["Store[Store Name]"] and "Store[Type]" in where and "all_types" in metrics:
                    # The layer keeps a (blank) store row for sales whose store is unknown. A filter on Store[Type]
                    # also removes Store's blank row in Power BI (its type is blank), so there is no such row, as
                    # ontiq gives; every other cell is equal.
                    bad = [k for k in bad if k[0] != ("None",)]
                assert not bad, (metrics, by, where, bad[:3])
                alike += 1
    assert alike == 36


@needs_ontiq
def test_without_powerbi_semantics_ontiq_keeps_its_own_rules(tmp_path):
    layer = BILayer(_spec())
    build(layer, tmp_path / "pilot.duckdb", rows=1000)
    export(layer, tmp_path / "ontiq", ontiq=ONTIQ, capture=tmp_path, powerbi=False)
    wh = Warehouse("local", str(tmp_path / "pilot.duckdb"))
    base, kit = BIToolkit(layer, wh), BIToolkit(layer, wh)
    kit.engine = OntiqEngine(tmp_path, layer, wh, ONTIQ)
    assert kit.engine.conv["powerbi_semantics"] is False
    by = ["Store[Type]", "Calendar[Date]:month"]
    got, want = kit.measure(["net_sales_ytd"], by), base.measure(["net_sales_ytd"], by)
    _, gaps = _differ(_cells(*got[:2], ["net_sales_ytd"]), _cells(*want[:2], ["net_sales_ytd"]))
    assert gaps  # months a store type has no rows in are left out, as ontiq's design says
    assert not any("periods of" in f for f in got[3])


@needs_ontiq
def test_power_bi_behaviour_ontiq_applies_is_a_footnote_in_the_models_words(shop):
    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    kit = BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    foot = kit.measure(["net_sales_ytd"], ["Store[Type]", "Calendar[Date]:month"])[3]
    assert "The periods of Calendar[Date] come from every period in the result: a Store[Type] with no rows in a " \
           "period shows the window values there" in foot


@needs_ontiq
def test_parallel_questions_run_on_several_sessions_and_answer_alike(shop):
    from concurrent.futures import ThreadPoolExecutor

    folder, layer = shop
    wh = Warehouse("local", str(folder / "pilot.duckdb"))
    kit = BIToolkit(layer, wh)
    kit.engine = OntiqEngine(folder, layer, wh, ONTIQ)
    asks = [(["net_sales"], ["Store[Type]"]), (["external"], []), (["share"], ["Store[Type]"]),
            (["discounted"], []), (["net_sales_pm"], ["Calendar[Date]:month"])] * 3
    one = [kit.measure(m, by) for m, by in asks]
    with ThreadPoolExecutor(8) as pool:
        many = list(pool.map(lambda a: kit.measure(*a), asks))
    for (m, _), x, y in zip(asks, one, many):  # DuckDB adds floats in parallel: the last digit may differ
        assert _cells(*y[:2], m) == pytest.approx(_cells(*x[:2], m), rel=1e-9)
    assert sum(s.proc is not None for s in kit.engine._sessions) > 1  # the pool ran them side by side
    kit.engine.close()
    assert all(s.proc is None for s in kit.engine._sessions)
