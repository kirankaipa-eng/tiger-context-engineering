"""Display names (binames.py): answers call measures by names people read, never by Power BI field names."""

import shutil
from pathlib import Path

import pytest

from insurance_context.binames import humanize, name_of

DEMO = Path(__file__).resolve().parents[1] / "build" / "pbi" / "plains-health"


@pytest.mark.parametrize("label, name", [
    ("Total_PMPMNetPaid_Medical", "PMPM net paid, medical"), ("Total_HCCClaimants_Medical", "HCC claimants, medical"),
    ("Total_ERVisitsPerK_Medical", "ER visits per 1,000, medical"), ("Total_AvgRisk_Medical", "Average risk, medical"),
    ("Total PMPM", "Total PMPM"), ("Rx PMPM", "Rx PMPM"), ("Medical Loss Ratio", "Medical Loss Ratio")])
def test_a_power_bi_name_is_made_readable_and_a_readable_one_is_left_alone(label, name):
    assert humanize(label) == name


def test_a_display_name_wins_and_the_layer_reads_names_yaml(tmp_path):
    assert name_of({"label": "Total_PMPMNetPaid_Medical", "display": "Medical PMPM, net paid"}, "k") == "Medical PMPM, net paid"
    assert name_of({"label": "Total_PMPMNetPaid_Medical"}, "k") == "PMPM net paid, medical"
    if not (DEMO / "capture.yaml").exists():
        pytest.skip("the demo model is not built here")
    from insurance_context.bilayer import BILayer
    shutil.copy(DEMO / "capture.yaml", tmp_path / "capture.yaml")
    (tmp_path / "names.yaml").write_text("total_pmpm: Total cost PMPM\nnot_a_measure: x\n")
    layer = BILayer.load(tmp_path)
    assert layer.metrics["total_pmpm"]["display"] == "Total cost PMPM" and "not_a_measure" not in layer.metrics
