"""Baseline-versus-automated impact analysis.

This module answers the only question a budget owner cares about: what changes
when 100% of partners are checked automatically instead of a 20% manual sample?
It measures recall and precision against the seeded ground truth, counts the
failures the sample never looked at, and converts reviewer time into minutes and
business-day cycle time.

Minute assumptions are stated in :mod:`partnerrisk.config`; they model a process
and are not measurements of a real team.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .config import CONTROL_TO_FAILURE, FAILURE_TYPES, Settings

logger = logging.getLogger(__name__)

FailurePair = tuple[str, str]


@dataclass
class ApproachResult:
    """Detection and effort outcomes for one review approach."""

    approach: str
    detected: set[FailurePair]
    false_positives: int
    total_minutes: float
    minutes_per_partner: float
    cycle_days_per_partner: float
    sampled_partners: int
    documents_reviewed: int
    access_grants_reviewed: int
    queue_items: int = 0

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serialisable view (sets converted to counts)."""
        return {
            "approach": self.approach,
            "detected": len(self.detected),
            "false_positives": int(self.false_positives),
            "total_minutes": round(self.total_minutes, 2),
            "minutes_per_partner": round(self.minutes_per_partner, 3),
            "cycle_days_per_partner": round(self.cycle_days_per_partner, 4),
            "sampled_partners": int(self.sampled_partners),
            "documents_reviewed": int(self.documents_reviewed),
            "access_grants_reviewed": int(self.access_grants_reviewed),
            "queue_items": int(self.queue_items),
        }


def truth_pairs(seeded_failures_df: pd.DataFrame) -> set[FailurePair]:
    """Collapse ground-truth rows to unique (partner, failure type) pairs.

    Args:
        seeded_failures_df: Ground-truth frame from the generator.

    Returns:
        The set of failures that any detection method is expected to find.
    """
    if seeded_failures_df.empty:
        return set()
    unique = seeded_failures_df[["partner_id", "failure_type"]].drop_duplicates()
    return {(str(row.partner_id), str(row.failure_type)) for row in unique.itertuples()}


def findings_to_pairs(findings_df: pd.DataFrame) -> set[FailurePair]:
    """Map control findings onto (partner, seeded-failure-type) pairs."""
    if findings_df.empty:
        return set()
    pairs: set[FailurePair] = set()
    for row in findings_df[["partner_id", "control_id"]].drop_duplicates().itertuples(index=False):
        failure_type = CONTROL_TO_FAILURE.get(str(row.control_id))
        if failure_type:
            pairs.add((str(row.partner_id), failure_type))
    return pairs


def simulate_manual_baseline(
    partners_df: pd.DataFrame,
    docs_df: pd.DataFrame,
    seeded_failures_df: pd.DataFrame,
    settings: Settings,
    access_grants_df: pd.DataFrame | None = None,
) -> ApproachResult:
    """Simulate today's sampled manual review.

    A seeded 20% sample of partners is reviewed artifact by artifact. A reviewer
    only has a chance to catch failures inside that sample, and catches each
    with the per-check rate in ``settings.manual_catch_rates``. Each sampled
    partner also has a ``settings.manual_false_positive_rate`` chance of an
    unfounded follow-up query.

    Args:
        partners_df: Partner population.
        docs_df: Onboarding documents (artifact volume).
        seeded_failures_df: Ground truth.
        settings: Sample rate, minute assumptions and catch rates.
        access_grants_df: Access grants (artifact volume); optional.

    Returns:
        An :class:`ApproachResult` for the manual process.
    """
    rng = np.random.default_rng(settings.seed + 100)
    n_partners = len(partners_df)
    n_sample = max(1, int(round(n_partners * settings.manual_sample_rate)))
    sampled_indices = sorted(rng.choice(n_partners, size=n_sample, replace=False).tolist())
    sampled_partners = set(partners_df.iloc[sampled_indices]["partner_id"].astype(str))
    sampled_partner_ids = sorted(sampled_partners)

    truth = truth_pairs(seeded_failures_df)
    in_sample = {pair for pair in truth if pair[0] in sampled_partners}

    detected: set[FailurePair] = set()
    for partner_id, failure_type in sorted(in_sample):
        catch_rate = settings.manual_catch_rates.get(failure_type, 0.0)
        if rng.random() < catch_rate:
            detected.add((partner_id, failure_type))

    docs_per_partner = docs_df.groupby("partner_id").size().to_dict()
    grants_per_partner: dict[str, int] = {}
    if access_grants_df is not None and not access_grants_df.empty:
        grants_per_partner = access_grants_df.groupby("partner_id").size().to_dict()

    documents_reviewed = 0
    grants_reviewed = 0
    total_minutes = 0.0
    for partner_id in sampled_partner_ids:
        documents = int(docs_per_partner.get(partner_id, 0))
        grants = int(grants_per_partner.get(partner_id, 0))
        documents_reviewed += documents
        grants_reviewed += grants
        total_minutes += documents * settings.manual_minutes_per_document
        total_minutes += grants * settings.manual_minutes_per_access_grant
        total_minutes += settings.manual_minutes_per_duplicate_check
        total_minutes += settings.manual_minutes_per_sod_check

    # A manual reviewer also raises unfounded follow-ups; model that as one
    # independent chance per sampled partner, not just clean partners, because a
    # partner with one real issue can still generate an unrelated false query.
    false_positives = int(
        sum(1 for _ in sampled_partners if rng.random() < settings.manual_false_positive_rate)
    )

    minutes_per_partner = total_minutes / n_sample
    cycle_days_per_partner = total_minutes / (
        n_sample * settings.manual_productive_hours_per_day * 60.0
    )
    logger.info(
        "manual baseline: sampled %d/%d partners, detected %d/%d seeded failures, %.0f minutes",
        n_sample,
        n_partners,
        len(detected),
        len(truth),
        total_minutes,
    )
    return ApproachResult(
        approach="manual_sampling",
        detected=detected,
        false_positives=false_positives,
        total_minutes=total_minutes,
        minutes_per_partner=minutes_per_partner,
        cycle_days_per_partner=cycle_days_per_partner,
        sampled_partners=n_sample,
        documents_reviewed=documents_reviewed,
        access_grants_reviewed=grants_reviewed,
        queue_items=n_sample,
    )


def measure_automated(
    findings_df: pd.DataFrame,
    extractions_df: pd.DataFrame,
    review_df: pd.DataFrame,
    settings: Settings,
    runtime_minutes: float | None = None,
) -> ApproachResult:
    """Measure the automated run's coverage and residual human effort.

    Args:
        findings_df: Control findings (the detection set).
        extractions_df: Extraction results (coverage denominator).
        review_df: Human-review queue; only these items need a person.
        settings: Per-exception minute assumption.
        runtime_minutes: Measured batch runtime; defaults to the configured value.

    Returns:
        An :class:`ApproachResult` for the automated process.
    """
    detected = findings_to_pairs(findings_df)
    queue_items = int(len(review_df))
    runtime = float(
        settings.automation_runtime_minutes if runtime_minutes is None else runtime_minutes
    )
    review_minutes = queue_items * settings.exception_minutes
    total_minutes = runtime + review_minutes
    n_partners = max(1, int(extractions_df["partner_id"].nunique()))
    minutes_per_partner = total_minutes / n_partners
    cycle_days_per_partner = total_minutes / (n_partners * settings.business_hours_per_day * 60.0)
    logger.info(
        "automated run: %d partners covered, %d findings, %d queue items, %.0f minutes",
        n_partners,
        len(detected),
        queue_items,
        total_minutes,
    )
    return ApproachResult(
        approach="automated",
        detected=detected,
        false_positives=0,
        total_minutes=total_minutes,
        minutes_per_partner=minutes_per_partner,
        cycle_days_per_partner=cycle_days_per_partner,
        sampled_partners=n_partners,
        documents_reviewed=int(len(extractions_df)),
        access_grants_reviewed=0,
        queue_items=queue_items,
    )


def _rates(detected: set[FailurePair], truth: set[FailurePair], false_positives: int) -> dict:
    """Compute recall and precision for a detection set."""
    true_positives = len(detected & truth)
    recall = true_positives / len(truth) if truth else 0.0
    precision = (
        true_positives / (true_positives + false_positives) if detected or false_positives else 0.0
    )
    return {
        "true_positives": true_positives,
        "recall": round(recall, 4),
        "precision": round(precision, 4),
        "false_positive_rate": round(false_positives / (true_positives + false_positives), 4)
        if (true_positives + false_positives)
        else 0.0,
    }


def compare(
    baseline: ApproachResult,
    automated: ApproachResult,
    seeded_failures_df: pd.DataFrame,
) -> dict[str, Any]:
    """Compute the business case from the two measured approaches.

    Args:
        baseline: Manual sampling result.
        automated: Automated result.
        seeded_failures_df: Ground truth.

    Returns:
        A metrics dictionary with recall/precision, missed exceptions,
        minutes saved and cycle-time reduction.
    """
    truth = truth_pairs(seeded_failures_df)
    automated_false_positives = len(automated.detected - truth)
    baseline_rates = _rates(baseline.detected, truth, baseline.false_positives)
    automated_rates = _rates(automated.detected, truth, automated_false_positives)

    caught = (automated.detected & truth) - baseline.detected
    caught_partner_ids = sorted({partner_id for partner_id, _ in caught})
    missed_by_automation = truth - automated.detected

    minutes_saved = baseline.total_minutes - automated.total_minutes
    minutes_saved_pct = (
        minutes_saved / baseline.total_minutes * 100.0 if baseline.total_minutes else 0.0
    )
    cycle_reduction_pct = (
        (baseline.cycle_days_per_partner - automated.cycle_days_per_partner)
        / baseline.cycle_days_per_partner
        * 100.0
        if baseline.cycle_days_per_partner
        else 0.0
    )
    population = max(automated.sampled_partners, 1)

    result: dict[str, Any] = {
        "population": population,
        "seeded_failures": len(truth),
        "baseline": {
            **baseline.as_dict(),
            "false_positives": int(baseline.false_positives),
            **baseline_rates,
        },
        "automated": {
            **automated.as_dict(),
            "false_positives": int(automated_false_positives),
            **automated_rates,
        },
        "exceptions_caught_manual_missed": len(caught),
        "exception_partner_ids": caught_partner_ids,
        "automated_missed": len(missed_by_automation),
        "manual_review_minutes_saved": round(minutes_saved, 2),
        "manual_review_minutes_saved_pct": round(minutes_saved_pct, 2),
        "cycle_time_reduction_pct": round(cycle_reduction_pct, 2),
        "exception_queue_size": automated.queue_items,
        "exception_queue_pct_of_population": round(automated.queue_items / population * 100.0, 2),
        "exception_queue_pct_of_documents": round(
            automated.queue_items / max(automated.documents_reviewed, 1) * 100.0, 2
        ),
        "recall_gain_pct_points": round(
            (automated_rates["recall"] - baseline_rates["recall"]) * 100.0, 2
        ),
        "sample_rate": settings_sample_rate(baseline, population),
        "by_failure_type": _failure_type_counts(truth),
    }
    return result


def settings_sample_rate(baseline: ApproachResult, population: int) -> float:
    """Derive the actual sample rate from the simulated sample size."""
    return round(baseline.sampled_partners / max(population, 1), 4)


def _failure_type_counts(truth: set[FailurePair]) -> dict[str, int]:
    """Count ground-truth cases per failure type (used in the report)."""
    counts: dict[str, int] = {failure_type: 0 for failure_type in FAILURE_TYPES}
    for _, failure_type in truth:
        counts[failure_type] = counts.get(failure_type, 0) + 1
    return counts


def write_impact_report(results: dict[str, Any], settings: Settings) -> dict[str, Path]:
    """Write the JSON metrics and a plain-English Markdown summary.

    Args:
        results: Output of :func:`compare`.
        settings: Supplies output paths and stated assumptions.

    Returns:
        Mapping with ``json`` and ``markdown`` paths.
    """
    settings.out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        **results,
        "assumptions": {
            "sample_rate": settings.manual_sample_rate,
            "manual_minutes_per_document": settings.manual_minutes_per_document,
            "manual_minutes_per_access_grant": settings.manual_minutes_per_access_grant,
            "manual_minutes_per_duplicate_check": settings.manual_minutes_per_duplicate_check,
            "manual_minutes_per_sod_check": settings.manual_minutes_per_sod_check,
            "manual_productive_hours_per_day": settings.manual_productive_hours_per_day,
            "exception_minutes": settings.exception_minutes,
            "automation_runtime_minutes": settings.automation_runtime_minutes,
            "manual_catch_rates": settings.manual_catch_rates,
            "note": "Minute values are stated process assumptions, not measured facts.",
        },
        "seed": settings.seed,
        "analysis_date": settings.analysis_date,
    }
    settings.impact_json_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")

    baseline = results["baseline"]
    automated = results["automated"]
    lines = [
        "# Baseline vs automated impact",
        "",
        f"Synthetic population: **{results['population']} partners**, "
        f"**{results['seeded_failures']} distinct seeded failures**.",
        "",
        "| Metric | Manual 20% sample | Automated + human queue |",
        "|---|---:|---:|",
        f"| Detection recall | {baseline['recall'] * 100:.1f}% | "
        f"{automated['recall'] * 100:.1f}% |",
        f"| Precision | {baseline['precision'] * 100:.1f}% | {automated['precision'] * 100:.1f}% |",
        f"| Failures detected | {baseline['detected']} | {automated['detected']} |",
        f"| False positives | {baseline['false_positives']} | {automated['false_positives']} |",
        f"| Reviewer minutes | {baseline['total_minutes']:,.0f} | "
        f"{automated['total_minutes']:,.0f} |",
        f"| Minutes per partner | {baseline['minutes_per_partner']:.2f} | "
        f"{automated['minutes_per_partner']:.2f} |",
        f"| Cycle days per partner | {baseline['cycle_days_per_partner']:.3f} | "
        f"{automated['cycle_days_per_partner']:.3f} |",
        "",
        "## Headline",
        "",
        f"- Automation caught **{results['exceptions_caught_manual_missed']}** seeded "
        f"failures the sample missed, across "
        f"**{len(results['exception_partner_ids'])}** partners.",
        f"- Reviewer minutes saved: **{results['manual_review_minutes_saved']:,.0f}** "
        f"({results['manual_review_minutes_saved_pct']:.1f}%).",
        f"- Cycle-time reduction: **{results['cycle_time_reduction_pct']:.1f}%**.",
        f"- Exception queue: **{results['exception_queue_size']}** items "
        f"({results['exception_queue_pct_of_population']:.1f}% of the partner population).",
        "",
        "## Stated assumptions",
        "",
        f"- Manual sample rate: {settings.manual_sample_rate:.0%} of partners.",
        f"- Document review: {settings.manual_minutes_per_document:.0f} minutes per document.",
        f"- Access review: {settings.manual_minutes_per_access_grant:.0f} minutes per grant.",
        f"- Duplicate check: {settings.manual_minutes_per_duplicate_check:.0f} "
        "minutes per partner.",
        f"- SOD check: {settings.manual_minutes_per_sod_check:.0f} minutes per partner.",
        f"- Human queue handling: {settings.exception_minutes:.0f} minutes per exception.",
        "- These are stated process assumptions, not measured facts. See docs/assumptions.md.",
        "",
    ]
    markdown_path = settings.out_dir / "impact_summary.md"
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("wrote impact report to %s and %s", settings.impact_json_path, markdown_path)
    return {"json": settings.impact_json_path, "markdown": markdown_path}
