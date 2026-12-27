#!/usr/bin/env python
"""Run document extraction and human-review routing.

Business purpose: produce reviewer-ready exception items from onboarding
documents and prove that every automated disposition is recorded in the
append-only audit log.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.datagen import generate_dataset, write_csv_copies  # noqa: E402
from partnerrisk.db import build_db  # noqa: E402
from partnerrisk.extract import extract_all, get_extractor  # noqa: E402
from partnerrisk.logging_utils import setup_logging  # noqa: E402
from partnerrisk.review import (  # noqa: E402
    reset_audit_log,
    route,
    verify_audit_log,
    write_exception_queue,
)
from partnerrisk.screening import partner_signal_flags  # noqa: E402

logger = logging.getLogger("run_extraction")


def _ensure_data(settings, fresh: bool) -> dict[str, pd.DataFrame]:
    """Ensure CSV tables exist, generating the dataset when necessary."""
    required = ["partners", "onboarding_docs"]
    if fresh or any(not (settings.data_dir / f"{name}.csv").exists() for name in required):
        frames = generate_dataset(settings)
        write_csv_copies(frames, settings)
        build_db(frames, settings)
    return {
        name: pd.read_csv(settings.data_dir / f"{name}.csv")
        for name in ("partners", "onboarding_docs")
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Extract partner onboarding documents with the offline stub or an "
            "OpenAI-compatible LLM, then route every decision to auto-accept, "
            "auto-reject or the human-review exception queue."
        )
    )
    parser.add_argument(
        "--extractor",
        choices=["stub", "llm"],
        default="stub",
        help="Extraction engine; llm needs OPENAI_API_KEY; the stub reads what the model fails on",
    )
    parser.add_argument("--fresh", action="store_true", help="Regenerate the synthetic dataset")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    setup_logging("DEBUG" if args.verbose else "INFO")
    settings = get_settings()
    frames = _ensure_data(settings, args.fresh)
    partners = frames["partners"]
    docs = frames["onboarding_docs"]

    extractor = get_extractor(args.extractor, settings)
    logger.info("using extractor: %s", extractor.name)
    extractions = extract_all(docs, extractor)

    flags = partner_signal_flags(partners, docs, settings)
    reset_audit_log(settings.audit_log_path)
    routed = route(extractions, settings, partners_df=partners, flags_df=flags)
    queue = write_exception_queue(routed, settings)
    routed.to_csv(settings.extractions_path, index=False)

    summary = verify_audit_log(settings.audit_log_path, expected_count=len(extractions))
    counts = routed["disposition"].value_counts()
    logger.info("dispositions:")
    for disposition in ("AUTO_ACCEPT", "AUTO_REJECT", "NEEDS_HUMAN_REVIEW"):
        logger.info("  %-20s %5d", disposition, int(counts.get(disposition, 0)))
    logger.info("mean confidence: %.3f", float(routed["confidence"].mean()))
    logger.info("queue items: %d", len(queue))
    logger.info("audit entries verified: %d", summary["entries"])
    logger.info("exception queue: %s", settings.exception_queue_path)
    logger.info("audit log: %s", settings.audit_log_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
