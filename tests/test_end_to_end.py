"""End-to-end test: one reduced pipeline run produces every promised artifact."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from partnerrisk.config import get_settings
from partnerrisk.findings_pack import build_all
from partnerrisk.pipeline import pipeline_artifact_paths, run_pipeline
from partnerrisk.review import verify_audit_log

EXPECTED_IMPACT_KEYS = {
    "population",
    "seeded_failures",
    "baseline",
    "automated",
    "exceptions_caught_manual_missed",
    "manual_review_minutes_saved",
    "cycle_time_reduction_pct",
    "exception_queue_size",
    "audit_entries",
}


@pytest.fixture(scope="module")
def end_to_end(tmp_path_factory: pytest.TempPathFactory):
    """Full pipeline plus findings pack on a 60-partner population."""
    out = tmp_path_factory.mktemp("e2e")
    settings = get_settings(n_partners=60, out_dir=out)
    result = run_pipeline(settings, extractor_name="stub", fresh=True)
    pack = build_all(settings)
    return settings, result, pack


def test_all_pipeline_artifacts_exist(end_to_end) -> None:
    """Every core artifact exists and is non-empty."""
    settings, result, _ = end_to_end
    for path in pipeline_artifact_paths(settings):
        assert path.exists(), path
        assert path.stat().st_size > 0, path
    assert len(result["findings"]) > 0
    assert len(result["queue"]) > 0


def test_findings_pack_artifacts_exist(end_to_end) -> None:
    """The control matrix, workbook and deck are produced from the run."""
    settings, _, pack = end_to_end
    for path in pack.values():
        assert path.exists()
        assert path.stat().st_size > 0


def test_impact_metrics_keys(end_to_end) -> None:
    """The impact document is complete and internally consistent."""
    settings, _, _ = end_to_end
    metrics = json.loads(settings.impact_json_path.read_text(encoding="utf-8"))
    assert EXPECTED_IMPACT_KEYS <= set(metrics)
    assert metrics["population"] == settings.n_partners
    assert metrics["automated"]["recall"] > metrics["baseline"]["recall"]
    assert metrics["manual_review_minutes_saved"] > 0
    assert 0 <= metrics["exception_queue_pct_of_population"] <= 100


def test_audit_log_verifies(end_to_end) -> None:
    """The audit log contains one entry per automated decision, with no gaps."""
    settings, result, _ = end_to_end
    summary = verify_audit_log(
        settings.audit_log_path,
        expected_count=len(result["extractions"]) + len(result["findings"]),
    )
    assert summary["entries"] == len(result["extractions"]) + len(result["findings"])


def test_risk_register_and_findings_are_consistent(end_to_end) -> None:
    """Scores reflect the findings file and every partner is ranked once."""
    settings, _, _ = end_to_end
    register = pd.read_csv(settings.risk_register_path)
    findings = pd.read_csv(settings.findings_path)
    assert register["partner_id"].is_unique
    assert len(register) == settings.n_partners
    assert register["risk_score"].between(0, 100).all()
    assert findings["partner_id"].isin(register["partner_id"]).all()
    assert (register["finding_count"] >= 0).all()
