#!/usr/bin/env python
"""Run the automated control suite and write findings and the risk register.

Business purpose: this is the repeatable checkpoint job. It can run in a
terminal or behind the Lambda handler, and its output is the reviewer's ranked
worklist plus the evidence behind every finding.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pandas as pd  # noqa: E402

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.controls import CONTROL_REGISTRY, run_all_controls  # noqa: E402
from partnerrisk.datagen import generate_dataset, write_csv_copies  # noqa: E402
from partnerrisk.db import build_db, connect  # noqa: E402
from partnerrisk.extract import StubExtractor, extract_all  # noqa: E402
from partnerrisk.logging_utils import setup_logging  # noqa: E402
from partnerrisk.scoring import (  # noqa: E402
    attach_overdue_exposure,
    score_partners,
    write_risk_register,
)

logger = logging.getLogger("run_controls")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Run SQL and Python control checks, score partners and write "
            "out/findings.csv and out/risk_register.csv."
        )
    )
    parser.add_argument(
        "--control-ids", nargs="*", default=None, help="Subset of control ids (default: all)"
    )
    parser.add_argument("--fresh", action="store_true", help="Regenerate the synthetic dataset")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    setup_logging("DEBUG" if args.verbose else "INFO")
    settings = get_settings()
    partners_path = settings.data_dir / "partners.csv"
    if args.fresh or not settings.db_path.exists() or not partners_path.exists():
        frames = generate_dataset(settings)
        write_csv_copies(frames, settings)
        build_db(frames, settings)

    if settings.extractions_path.exists():
        extractions = pd.read_csv(settings.extractions_path)
    else:
        docs = pd.read_csv(settings.data_dir / "onboarding_docs.csv")
        extractions = extract_all(docs, StubExtractor())
        extractions.to_csv(settings.extractions_path, index=False)

    partners = pd.read_csv(partners_path)
    invoices = pd.read_csv(settings.data_dir / "invoices.csv")
    partners = attach_overdue_exposure(partners, invoices)

    conn = connect(settings)
    try:
        findings = run_all_controls(conn, extractions, settings, control_ids=args.control_ids)
    finally:
        conn.close()
    settings.out_dir.mkdir(parents=True, exist_ok=True)
    findings.to_csv(settings.findings_path, index=False)

    scored = score_partners(findings, partners, settings)
    top = write_risk_register(scored, settings)

    logger.info("findings by control:")
    for control_id in args.control_ids or list(CONTROL_REGISTRY):
        count = int((findings["control_id"] == control_id).sum()) if not findings.empty else 0
        logger.info("  %-24s %4d", control_id, count)
    logger.info(
        "total findings: %d across %d partners", len(findings), scored["finding_count"].gt(0).sum()
    )
    logger.info(
        "risk tiers: %s",
        {k: int(v) for k, v in scored["risk_tier"].value_counts().items()},
    )
    logger.info("top %d exceptions written to %s", len(top), settings.risk_register_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
