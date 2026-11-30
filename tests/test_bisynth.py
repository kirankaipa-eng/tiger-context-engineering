"""Synthetic rows for a capture (docs/powerbi/ONTIQ_SPEC.md, "Synthetic data"): deterministic, keys that
join, and the values the measures compare columns to."""

import copy

import duckdb

from insurance_context.bilayer import BILayer
from insurance_context.bisynth import build, literals

from test_metricview import SPEC


def _spec():
    spec = copy.deepcopy(SPEC)  # DuckDB reserves the catalog name main
    for t in spec["tables"].values():
        t["table"] = t["table"].replace("main.", "pilot.", 1)
    return spec


def _dump(db) -> dict:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return {t: con.execute(f"SELECT * FROM shop.{t} ORDER BY ALL").fetchall() for t in ("sales", "store", "calendar")}
    finally:
        con.close()


def test_the_same_seed_gives_the_same_rows(tmp_path):
    layer = BILayer(_spec())
    a, b, c = (tmp_path / x for x in "abc")
    for folder, seed in ((a, 3), (b, 3), (c, 4)):
        folder.mkdir()
        build(layer, folder / "pilot.duckdb", rows=300, seed=seed)
    assert _dump(a / "pilot.duckdb") == _dump(b / "pilot.duckdb")
    assert _dump(c / "pilot.duckdb")["sales"] != _dump(a / "pilot.duckdb")["sales"]


def test_keys_join_except_the_deliberate_orphans(tmp_path):
    counts = build(BILayer(_spec()), tmp_path / "pilot.duckdb", rows=1000)
    assert counts["Sales"] == 1000 and counts["Calendar"] == 36
    assert (tmp_path / "pilot.duckdb.about").read_text().startswith("synthetic data from bisynth (seed 7), not real rows")
    con = duckdb.connect(str(tmp_path / "pilot.duckdb"), read_only=True)
    assert con.execute("SELECT count(*) = count(DISTINCT id) FROM shop.store").fetchone()[0]
    assert con.execute("SELECT count(*) = count(DISTINCT d) FROM shop.calendar").fetchone()[0]
    stray = con.execute("SELECT count(*) FROM shop.sales s LEFT JOIN shop.store t ON t.id = s.store_id "
                        "WHERE t.id IS NULL AND s.store_id <> -1").fetchone()[0]
    orphans = con.execute("SELECT count(*) FROM shop.sales WHERE store_id = -1").fetchone()[0]
    assert stray == 0 and 0 < orphans < 100
    assert con.execute("SELECT count(*) FROM shop.sales s JOIN shop.calendar c ON c.d = s.order_date").fetchone()[0] > 900


def test_every_compared_value_is_in_its_column_with_one_that_matches_none(tmp_path):
    layer = BILayer(_spec())
    assert literals(layer)[("Sales", "Status")] == ["Sold"]
    assert literals(layer)[("Store", "Type")] == ["External"]
    build(layer, tmp_path / "pilot.duckdb", rows=200)
    con = duckdb.connect(str(tmp_path / "pilot.duckdb"), read_only=True)
    assert {r[0] for r in con.execute("SELECT DISTINCT status FROM shop.sales").fetchall()} == {"Sold", "other"}
    assert {"External", "other"} <= {r[0] for r in con.execute("SELECT DISTINCT kind FROM shop.store").fetchall()}
