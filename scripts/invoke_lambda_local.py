#!/usr/bin/env python
"""Invoke the Lambda-style control handler locally with a sample event.

Business purpose: prove the serverless boundary works without deploying it, and
print the same per-control summary CloudWatch would show.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pandas as pd  # noqa: E402

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.datagen import generate_dataset, write_csv_copies  # noqa: E402
from partnerrisk.db import build_db  # noqa: E402
from partnerrisk.extract import StubExtractor, extract_all  # noqa: E402
from partnerrisk.lambda_handler import lambda_handler  # noqa: E402
from partnerrisk.logging_utils import setup_logging  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code (0 when the handler returns 200).
    """
    parser = argparse.ArgumentParser(
        description=(
            "Invoke lambda_handler locally with a sample event. Builds the warehouse "
            "and extractions first if they are missing."
        )
    )
    parser.add_argument(
        "--control-ids",
        nargs="*",
        default=None,
        help="Control ids to run (default: all controls)",
    )
    parser.add_argument(
        "--partner-ids",
        nargs="*",
        default=None,
        help="Optional partner filter, for example P0001 P0002",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    setup_logging("DEBUG" if args.verbose else "INFO")
    settings = get_settings()

    if not settings.db_path.exists() or not settings.extractions_path.exists():
        frames = generate_dataset(settings)
        write_csv_copies(frames, settings)
        build_db(frames, settings)
        extractions = extract_all(
            pd.read_csv(settings.data_dir / "onboarding_docs.csv"), StubExtractor()
        )
        extractions.to_csv(settings.extractions_path, index=False)

    event: dict[str, object] = {}
    if args.control_ids:
        event["control_ids"] = args.control_ids
    if args.partner_ids:
        event["partner_ids"] = args.partner_ids

    response = lambda_handler(event, None)
    print(json.dumps(response, indent=2, sort_keys=True))  # noqa: T201 - CLI output
    return 0 if response.get("statusCode") == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
