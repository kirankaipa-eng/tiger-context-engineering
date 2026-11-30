"""The capture as an Ossie model for ontiq: shapes always; numbers against the layer's compiler when an
ontiq binary is given (ONTIQ_BIN; on macOS also DYLD_LIBRARY_PATH to its DuckDB library)."""

import copy
import json
import os
from pathlib import Path

import duckdb
import pytest
import yaml

from insurance_context.bilayer import BILayer, import_pbix
from insurance_context.biossie import export, parity

from _samples import GET_IT, SAMPLE_PBIX
from test_metricview import SPEC

ONTIQ = os.environ.get("ONTIQ_BIN")
needs_ontiq = pytest.mark.skipif(not (ONTIQ and Path(ONTIQ).exists()), reason="set ONTIQ_BIN to an ontiq binary")


@pytest.fixture
def out(tmp_path):
    export(BILayer(SPEC), tmp_path)
    return yaml.safe_load((tmp_path / "shop.ontiq.yaml").read_text()), yaml.safe_load(
        (tmp_path / "conversion.yaml").read_text())


def _metric(doc, name):
    return next(m for m in doc["metrics"] if m["name"] == name)


def _ontiq(doc, name):
    return _metric(doc, name)["nonportable_extensions"][0]["data"]


def test_tables_and_joins_become_datasets_and_relationships(out):
    doc, conv = out
    sales = next(d for d in doc["datasets"] if d["name"] == "sales")
    assert sales["source"] == "main.shop.sales"
    assert {"name": "date", "label": "Date", "expression": {"sql": "order_date"}, "dimension": {"is_time": True}} in sales["fields"]
    store = next(d for d in doc["datasets"] if d["name"] == "store")
    assert store["primary_key"] == ["storeid"]
    assert {"name": "store_name", "label": "Store Name", "expression": {"sql": '"store name"'}} in store["fields"]
    assert {(r["from"], r["to"], r["from_columns"][0]) for r in doc["relationships"]} == {
        ("sales", "store", "storeid"), ("sales", "calendar", "date")}
    assert conv["fields"]["Store[Store Name]"] == "store.store_name"


def test_measures_become_metrics_windows_and_composes(out):
    doc, conv = out
    assert _metric(doc, "net_sales")["expression"]["sql"] == "SUM(sales.amount) FILTER (WHERE (sales.status = 'Sold'))"
    assert _ontiq(doc, "net_sales_pm")["window"] == {"type": "offset", "periods": 1, "unit": "month", "calculation": "value"}
    assert _ontiq(doc, "net_sales_py")["window"]["unit"] == "year"
    assert _ontiq(doc, "net_sales_ytd")["window"] == {"type": "cumulative", "reset": "year"}
    disc = _ontiq(doc, "discounted")
    assert disc["compose"]["expr"] == "(net_sales * (1 - ((PARAM('discount') / nullif(100, 0)))))"
    assert disc["compose"]["unreachable"] == "repeat"  # Power BI: a part that cannot reach a column repeats
    assert doc["nonportable_extensions"][0]["data"]["window_cells"] == "calendar"
    assert conv["powerbi_semantics"] is True
    assert disc["params"] == [{"name": "discount", "type": "int", "min": 0, "max": 50, "default": 10}]
    assert "inlined" in conv["metrics"]["discount_value"]


def test_what_has_no_ontiq_form_says_why(out):
    doc, conv = out
    m = conv["metrics"]
    assert m["store_rank"] == {"metric": "net_sales", "variation": "rank_store_store_name"}
    assert m["top3"]["skipped"].startswith("reads store_rank")  # a rank inside a formula: never its base metric
    assert m["label"]["value_of"] == "net_sales"
    names = {x["name"] for x in doc["metrics"]}
    assert not names & {"top3", "label", "store_rank"}
    variations = doc["nonportable_extensions"][0]["data"]["variations"]
    assert variations == [{"name": "rank_store_store_name",
                           "steps": [{"rank": {"function": "rank", "over": ["store.store_name"]}}]}]


def test_a_filter_on_another_table_is_a_filter_metric_over_a_hidden_base(out):
    doc, conv = out
    assert conv["metrics"]["external"] == {"metric": "external"}
    ext = _ontiq(doc, "external")
    assert ext["filter"] == {"base": "external_base", "where": "(store.type = 'External')"}
    assert ext["requires"] == ["filter"]
    base = _metric(doc, "external_base")
    assert base["expression"]["sql"] == "SUM(sales.amount) FILTER (WHERE (sales.status = 'Sold'))"
    assert conv["metrics"]["share"] == {"metric": "share"}  # a formula over it converts too


def test_every_ontiq_entry_carries_the_envelope(out):
    doc, _ = out
    entries = [e for x in [doc, *doc["metrics"], *doc["relationships"], *doc["datasets"],
                           *[m for d in doc["datasets"] for m in d.get("metrics", [])]]
               for e in x.get("nonportable_extensions", [])]
    assert entries
    for e in entries:
        keys = sorted(k for k in e["data"] if k not in ("v", "requires"))
        assert e["data"]["v"] == "1.0" and e["data"]["requires"] == keys


def test_a_text_slicer_is_a_string_parameter(tmp_path):
    spec = copy.deepcopy(SPEC)
    spec["parameters"]["basis"] = {"label": "Basis", "table": "Basis", "column": "Type",
                                   "choices": ["Allowed", "Paid"], "default": None}
    spec["metrics"]["by_basis"] = {"label": "By Basis", "status": "captured",
                                   "formula": "CASE WHEN ({$basis} = 'Allowed') THEN {net_sales} ELSE 0 END"}
    export(BILayer(spec), tmp_path)
    doc = yaml.safe_load((tmp_path / "shop.ontiq.yaml").read_text())
    conv = yaml.safe_load((tmp_path / "conversion.yaml").read_text())
    assert _ontiq(doc, "by_basis")["params"] == [{"name": "basis", "type": "string",
                                                  "allowed": ["Allowed", "Paid"], "default": "Allowed"}]
    assert conv["parameters"]["basis"]["default_assumed"] is True


def test_the_portable_model_is_the_extended_one_less_its_extensions(tmp_path):
    export(BILayer(SPEC), tmp_path)
    plain = yaml.safe_load((tmp_path / "shop.ossie.yaml").read_text())
    conv = yaml.safe_load((tmp_path / "conversion.yaml").read_text())
    assert conv["ossie"] == "shop.ontiq.yaml" and conv["portable"] == "shop.ossie.yaml"
    assert "nonportable_extensions" not in json.dumps(plain)
    assert {m["name"] for m in plain["metrics"]} == {"net_sales", "external_base"}  # the rest need ONTIQ
    assert len(plain["relationships"]) == 2
    assert conv["connect"]["databricks"] == {"catalog": "main", "schema": "shop", "serve":
        "ontiq serve --stdio --model shop.ontiq.yaml --databricks <profile> --warehouse <id>"}


# ------------------------------------------------------------------ numbers, with ontiq

def _parity(layer, conv, model: Path, db: Path, dims: list[str], params: dict) -> int:
    """How many answers ontiq and the capture's compiler gave alike; fails on any other outcome than
    alike or both refusing (a window asked without a date grain)."""
    res = parity(layer, conv, model, db, dims, params, ONTIQ)
    # ontiq follow-up: a formula part that cannot reach a column repeats (Power BI semantics) only when it is a
    # plain or filter metric. WIF Units Returned divides by CALCULATE(DISTINCTCOUNT(Calendar[Date]),
    # ALL('Calendar')), a level of detail, so by Product it is still refused (K2014) where Power BI repeats it.
    lod_part = {"wif_units_returned", "wif_units_returned_average"}
    problems = [p for p in res["problems"] if not (p[0] in lod_part and "ontiq K2014" in p[2])]
    assert not problems, problems
    return res["match"]


@needs_ontiq
def test_ontiq_answers_what_the_layer_computes(tmp_path):
    spec = copy.deepcopy(SPEC)  # DuckDB reserves the catalog name main; imports name theirs pilot
    for t in spec["tables"].values():
        t["table"] = t["table"].replace("main.", "pilot.", 1)
    db = tmp_path / "pilot.duckdb"
    con = duckdb.connect(str(db))
    con.execute("""
        CREATE SCHEMA shop;
        CREATE TABLE shop.store (id INTEGER, kind VARCHAR, "store name" VARCHAR);
        INSERT INTO shop.store VALUES (1, 'External', 'North'), (2, 'Internal', 'South'), (3, 'External', 'East');
        CREATE TABLE shop.calendar AS SELECT CAST(d AS DATE) AS d FROM range(DATE '2023-01-01', DATE '2025-01-01', INTERVAL 1 DAY) t(d);
        CREATE TABLE shop.sales AS SELECT CAST(10 + (i * 37) % 90 AS DOUBLE) AS amount,
            CASE WHEN i % 4 = 0 THEN 'Returned' ELSE 'Sold' END AS status, 1 + i % 3 AS store_id,
            CAST(DATE '2023-01-01' + CAST((i * 13) % 730 AS INTEGER) AS DATE) AS order_date
          FROM range(2000) t(i);
    """)
    con.close()
    layer = BILayer(spec)
    export(layer, tmp_path / "o", ontiq=ONTIQ, capture=tmp_path)
    conv = yaml.safe_load((tmp_path / "o" / "conversion.yaml").read_text())
    assert conv["connect"]["duckdb"]["db"] == str(db.resolve())
    assert not any("ontiq K" in str(v.get("skipped")) for v in conv["metrics"].values())
    n = _parity(layer, conv, tmp_path / "o" / conv["ossie"], db,
                ["Store[Type]", "Store[Store Name]", "Calendar[Date]:month"], {"discount": 20})
    assert n == 19  # 7 metrics x 4 asks, less the 9 windows asked without a month (both refuse)


@needs_ontiq
@pytest.mark.skipif(not SAMPLE_PBIX.exists(), reason=f"sample .pbix not here: {GET_IT}")
def test_the_sample_pbix_through_ontiq_matches_the_layer(tmp_path):
    pytest.importorskip("pbixray")
    import_pbix(SAMPLE_PBIX, tmp_path / "cap", catalog="pilot")
    layer = BILayer.load(tmp_path / "cap")
    export(layer, tmp_path / "o", ontiq=ONTIQ)
    conv = yaml.safe_load((tmp_path / "o" / "conversion.yaml").read_text())
    n = _parity(layer, conv, tmp_path / "o" / conv["ossie"], tmp_path / "cap" / "pilot.duckdb",
                ["Product[Category]", "Store[Store]", "Calendar[Date]:month"], {"pct_return_rate": 25})
    assert n >= 60


@needs_ontiq
def test_on_synthetic_rows_ontiq_answers_what_the_layer_computes(tmp_path):
    from insurance_context.bisynth import build
    spec = copy.deepcopy(SPEC)
    for t in spec["tables"].values():
        t["table"] = t["table"].replace("main.", "pilot.", 1)
    layer = BILayer(spec)
    build(layer, tmp_path / "pilot.duckdb", rows=1000)
    export(layer, tmp_path / "o", ontiq=ONTIQ, capture=tmp_path)
    conv = yaml.safe_load((tmp_path / "o" / "conversion.yaml").read_text())
    res = parity(layer, conv, tmp_path / "o" / conv["ossie"], tmp_path / "pilot.duckdb",
                 ["Store[Type]", "Calendar[Date]:month"], {"discount": 20}, ONTIQ)
    # the orphan dates' undated month included: ontiq's cumulative reads NULL there, as DAX gives BLANK
    assert not res["problems"], res["problems"]
    assert res["match"] == 15  # 7 metrics x 3 asks, less the 6 windows asked without a month
