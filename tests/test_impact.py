"""Tests for the baseline-versus-automated impact analysis."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from partnerrisk.config import get_settings
from partnerrisk.impact import (
    ApproachResult,
    compare,
    simulate_manual_baseline,
    truth_pairs,
)
from partnerrisk.pipeline import run_pipeline

EXPECTED_TOP_LEVEL_KEYS = {
    "population",
    "seeded_failures",
    "baseline",
    "automated",
    "exceptions_caught_manual_missed",
    "exception_partner_ids",
    "automated_missed",
    "manual_review_minutes_saved",
    "manual_review_minutes_saved_pct",
    "cycle_time_reduction_pct",
    "exception_queue_size",
    "exception_queue_pct_of_population",
    "exception_queue_pct_of_documents",
    "recall_gain_pct_points",
    "sample_rate",
    "by_failure_type",
    "assumptions",
    "seed",
    "analysis_date",
    "audit_entries",
}

EXPECTED_APPROACH_KEYS = {
    "approach",
    "detected",
    "false_positives",
    "total_minutes",
    "minutes_per_partner",
    "cycle_days_per_partner",
    "sampled_partners",
    "documents_reviewed",
    "access_grants_reviewed",
    "queue_items",
    "true_positives",
    "recall",
    "precision",
    "false_positive_rate",
}


def _truth() -> pd.DataFrame:
    """Four seeded failures for a hand-checked recall fixture."""
    return pd.DataFrame(
        [
            {"partner_id": "P1", "failure_type": "MISSING_DOC", "detail": "test"},
            {"partner_id": "P2", "failure_type": "EXPIRED_DOC", "detail": "test"},
            {"partner_id": "P3", "failure_type": "SANCTIONS_HIT", "detail": "test"},
            {"partner_id": "P4", "failure_type": "SOD_CONFLICT", "detail": "test"},
        ]
    )


def test_truth_pairs_collapse_duplicates() -> None:
    """Multiple document failures on one partner count as one control failure."""
    truth = pd.DataFrame(
        [
            {"partner_id": "P1", "failure_type": "MISSING_DOC", "detail": "W9"},
            {"partner_id": "P1", "failure_type": "MISSING_DOC", "detail": "BANK_LETTER"},
        ]
    )
    assert truth_pairs(truth) == {("P1", "MISSING_DOC")}


def test_hand_checked_recall_and_precision() -> None:
    """Recall and precision match a hand calculation on a four-failure fixture."""
    baseline = ApproachResult(
        approach="manual_sampling",
        detected={("P1", "MISSING_DOC"), ("P2", "EXPIRED_DOC")},
        false_positives=1,
        total_minutes=1000.0,
        minutes_per_partner=20.0,
        cycle_days_per_partner=0.20,
        sampled_partners=50,
        documents_reviewed=250,
        access_grants_reviewed=40,
        queue_items=50,
    )
    automated = ApproachResult(
        approach="automated",
        detected={
            ("P1", "MISSING_DOC"),
            ("P2", "EXPIRED_DOC"),
            ("P3", "SANCTIONS_HIT"),
            ("P4", "SOD_CONFLICT"),
        },
        false_positives=0,
        total_minutes=100.0,
        minutes_per_partner=1.0,
        cycle_days_per_partner=0.02,
        sampled_partners=50,
        documents_reviewed=250,
        access_grants_reviewed=40,
        queue_items=10,
    )
    result = compare(baseline, automated, _truth())
    assert result["baseline"]["recall"] == 0.5
    assert result["baseline"]["precision"] == round(2 / 3, 4)
    assert result["automated"]["recall"] == 1.0
    assert result["automated"]["precision"] == 1.0
    assert result["exceptions_caught_manual_missed"] == 2
    assert result["exception_partner_ids"] == ["P3", "P4"]
    assert result["manual_review_minutes_saved"] == 900.0
    assert result["manual_review_minutes_saved_pct"] == 90.0
    assert result["cycle_time_reduction_pct"] == 90.0


@pytest.fixture(scope="module")
def pipeline_result(tmp_path_factory: pytest.TempPathFactory):
    """One reduced full run reused by the impact assertions."""
    out = tmp_path_factory.mktemp("impact")
    settings = get_settings(n_partners=80, out_dir=out)
    return run_pipeline(settings, extractor_name="stub", fresh=True)


def test_automated_recall_beats_baseline(pipeline_result) -> None:
    """On the real pipeline, automation covers far more of the ground truth."""
    impact = pipeline_result["impact"]
    assert impact["automated"]["recall"] >= impact["baseline"]["recall"]
    assert impact["automated"]["recall"] > 0.95
    assert impact["exceptions_caught_manual_missed"] > 0
    assert impact["manual_review_minutes_saved"] > 0


def test_minutes_saved_matches_stated_assumptions(pipeline_result) -> None:
    """Minute arithmetic is exactly the documented per-artifact assumptions."""
    settings = pipeline_result["settings"]
    frames = pipeline_result["frames"]
    baseline = pipeline_result["impact"]["baseline"]
    automated = pipeline_result["impact"]["automated"]

    expected_baseline = (
        baseline["documents_reviewed"] * settings.manual_minutes_per_document
        + baseline["access_grants_reviewed"] * settings.manual_minutes_per_access_grant
        + baseline["sampled_partners"]
        * (settings.manual_minutes_per_duplicate_check + settings.manual_minutes_per_sod_check)
    )
    assert baseline["total_minutes"] == pytest.approx(expected_baseline, abs=0.01)

    expected_automated = (
        settings.automation_runtime_minutes
        + pipeline_result["impact"]["exception_queue_size"] * settings.exception_minutes
    )
    assert automated["total_minutes"] == pytest.approx(expected_automated, abs=0.01)
    assert pipeline_result["impact"]["manual_review_minutes_saved"] == pytest.approx(
        expected_baseline - expected_automated, abs=0.01
    )
    assert len(frames["partners"]) == settings.n_partners


def test_impact_json_has_every_documented_key(pipeline_result) -> None:
    """impact_metrics.json is complete enough to write the README from."""
    settings = pipeline_result["settings"]
    payload = json.loads(settings.impact_json_path.read_text(encoding="utf-8"))
    assert EXPECTED_TOP_LEVEL_KEYS <= set(payload)
    assert EXPECTED_APPROACH_KEYS <= set(payload["baseline"])
    assert EXPECTED_APPROACH_KEYS <= set(payload["automated"])
    assert payload["audit_entries"] > 0
    assert payload["assumptions"]["sample_rate"] == settings.manual_sample_rate


def test_baseline_simulation_is_seeded(tmp_path) -> None:
    """The same inputs and seed produce the same detected set."""
    settings = get_settings(n_partners=60, out_dir=tmp_path)
    from partnerrisk.datagen import generate_dataset

    frames = generate_dataset(settings)
    first = simulate_manual_baseline(
        frames["partners"],
        frames["onboarding_docs"],
        frames["seeded_failures"],
        settings,
        access_grants_df=frames["access_grants"],
    )
    second = simulate_manual_baseline(
        frames["partners"],
        frames["onboarding_docs"],
        frames["seeded_failures"],
        settings,
        access_grants_df=frames["access_grants"],
    )
    assert first.detected == second.detected
    assert first.total_minutes == second.total_minutes
