"""Single orchestrator for the full partner-risk pipeline.

The pipeline is intentionally linear and idempotent:

    generate -> extract -> route -> controls -> score -> impact -> artifacts

Everything a reviewer needs is produced by one call, which is also what CI runs
as a smoke test. Regenerating data is explicit (``fresh=True``); otherwise
existing CSV copies are reused.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from .config import Settings, get_settings
from .controls import run_all_controls
from .datagen import generate_dataset, load_csv_copies, write_csv_copies
from .db import build_db, connect
from .extract import extract_all, get_extractor
from .impact import compare, measure_automated, simulate_manual_baseline, write_impact_report
from .review import AuditWriter, reset_audit_log, route, verify_audit_log, write_exception_queue
from .scoring import attach_overdue_exposure, score_partners, write_risk_register
from .screening import partner_signal_flags

logger = logging.getLogger(__name__)

_REQUIRED_TABLES = ("partners", "onboarding_docs", "orders", "invoices", "access_grants")


def _data_present(settings: Settings) -> bool:
    """Whether all CSV copies and the warehouse already exist."""
    return settings.db_path.exists() and all(
        (settings.data_dir / f"{name}.csv").exists() for name in _REQUIRED_TABLES
    )


def run_pipeline(
    settings: Settings | None = None,
    extractor_name: str = "stub",
    fresh: bool = True,
) -> dict[str, Any]:
    """Run every stage and write all core artifacts.

    Args:
        settings: Run configuration; defaults to :func:`get_settings`.
        extractor_name: ``stub`` (offline default) or ``llm``.
        fresh: Regenerate the synthetic data instead of reusing CSV copies.

    Returns:
        A dictionary with the working frames, findings, scores and impact
        metrics, plus a ``artifacts`` list of written paths.
    """
    settings = settings or get_settings()
    settings.out_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()

    regenerate = fresh or not _data_present(settings)
    if regenerate:
        frames = generate_dataset(settings)
        write_csv_copies(frames, settings)
        build_db(frames, settings)
    else:
        frames = load_csv_copies(settings)
        logger.info("reusing existing CSV copies under %s", settings.data_dir)
    partners = frames["partners"]
    docs = frames["onboarding_docs"]

    extractor = get_extractor(extractor_name, settings)
    extractions = extract_all(docs, extractor)
    flags = partner_signal_flags(partners, docs, settings)

    reset_audit_log(settings.audit_log_path)
    audit = AuditWriter(settings.audit_log_path, settings)
    routed = route(
        extractions,
        settings,
        partners_df=partners,
        flags_df=flags,
        audit_writer=audit,
    )
    queue = write_exception_queue(routed, settings)
    extractions.to_csv(settings.extractions_path, index=False)

    conn = connect(settings)
    try:
        findings = run_all_controls(conn, extractions, settings, audit_writer=audit)
    finally:
        conn.close()
    findings.to_csv(settings.findings_path, index=False)

    partners_with_exposure = attach_overdue_exposure(partners, frames["invoices"])
    scored = score_partners(findings, partners_with_exposure, settings)
    write_risk_register(scored, settings)

    baseline = simulate_manual_baseline(
        partners,
        docs,
        frames["seeded_failures"],
        settings,
        access_grants_df=frames["access_grants"],
    )
    automated = measure_automated(findings, extractions, queue, settings)
    impact = compare(baseline, automated, frames["seeded_failures"])

    audit_summary = verify_audit_log(
        settings.audit_log_path,
        expected_count=len(extractions) + len(findings),
    )
    impact["audit_entries"] = audit_summary["entries"]
    write_impact_report(impact, settings)

    elapsed = time.perf_counter() - started
    logger.info(
        "pipeline complete in %.2fs; %d extraction decisions + %d findings audited",
        elapsed,
        len(extractions),
        len(findings),
    )

    impact["pipeline_seconds_measured"] = round(elapsed, 3)
    artifacts = [
        settings.db_path,
        settings.exception_queue_path,
        settings.audit_log_path,
        settings.extractions_path,
        settings.findings_path,
        settings.risk_register_path,
        settings.impact_json_path,
        settings.out_dir / "impact_summary.md",
    ]
    impact["artifacts_written"] = len(artifacts)
    return {
        "settings": settings,
        "frames": frames,
        "extractions": extractions,
        "routed": routed,
        "queue": queue,
        "findings": findings,
        "scored": scored,
        "impact": impact,
        "artifacts": artifacts,
    }


def pipeline_summary(result: dict[str, Any]) -> list[str]:
    """Format the headline metrics as printable lines.

    Args:
        result: Return value of :func:`run_pipeline`.

    Returns:
        Lines ready for a terminal summary block.
    """
    impact = result["impact"]
    baseline = impact["baseline"]
    automated = impact["automated"]
    frames = result["frames"]
    return [
        "=== PartnerOnboardRisk pipeline ===",
        f"Partners: {len(frames['partners'])} | documents: {len(frames['onboarding_docs'])} | "
        f"orders: {len(frames['orders'])} | invoices: {len(frames['invoices'])}",
        f"Seeded failures: {impact['seeded_failures']} distinct partner/type pairs",
        f"Findings: {len(result['findings'])} | queue: {impact['exception_queue_size']} items "
        f"({impact['exception_queue_pct_of_population']:.1f}% of partners)",
        f"Recall: manual {baseline['recall'] * 100:.1f}% -> automated "
        f"{automated['recall'] * 100:.1f}% | Precision: manual "
        f"{baseline['precision'] * 100:.1f}% -> automated {automated['precision'] * 100:.1f}%",
        f"Failures the sample missed: {impact['exceptions_caught_manual_missed']} across "
        f"{len(impact['exception_partner_ids'])} partners",
        f"Reviewer minutes saved: {impact['manual_review_minutes_saved']:,.0f} "
        f"({impact['manual_review_minutes_saved_pct']:.1f}%)",
        f"Cycle-time reduction: {impact['cycle_time_reduction_pct']:.1f}%",
        f"Audit entries: {impact['audit_entries']}",
        f"Risk register: {result['settings'].risk_register_path}",
        f"Impact report: {result['settings'].impact_json_path}",
    ]


def pipeline_artifact_paths(settings: Settings) -> list[Path]:
    """Return every path a full run is expected to create."""
    return [
        settings.db_path,
        settings.exception_queue_path,
        settings.audit_log_path,
        settings.extractions_path,
        settings.findings_path,
        settings.risk_register_path,
        settings.impact_json_path,
        settings.out_dir / "impact_summary.md",
    ]


__all__ = ["pipeline_artifact_paths", "pipeline_summary", "run_pipeline"]
