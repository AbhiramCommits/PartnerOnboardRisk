#!/usr/bin/env python
"""Generate the synthetic partner lifecycle, write the warehouse and print counts.

Business purpose: this is the data foundation for every downstream control. It
plants a known set of failures so the automation's recall can be measured rather
than asserted.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.datagen import generate_dataset, write_csv_copies  # noqa: E402
from partnerrisk.db import build_db, connect, table_counts  # noqa: E402
from partnerrisk.logging_utils import setup_logging  # noqa: E402

logger = logging.getLogger("generate_data")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Generate synthetic partner data, seeded control failures and the SQLite warehouse."
        )
    )
    parser.add_argument("--n-partners", type=int, default=None, help="Override population size")
    parser.add_argument("--seed", type=int, default=None, help="Override random seed")
    parser.add_argument(
        "--out-dir", type=Path, default=None, help="Override output directory (default: out/)"
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    setup_logging("DEBUG" if args.verbose else "INFO")
    overrides: dict[str, object] = {}
    if args.n_partners is not None:
        overrides["n_partners"] = args.n_partners
    if args.seed is not None:
        overrides["seed"] = args.seed
    if args.out_dir is not None:
        overrides["out_dir"] = args.out_dir
    settings = get_settings(**overrides)

    frames = generate_dataset(settings)
    write_csv_copies(frames, settings)
    build_db(frames, settings)

    conn = connect(settings)
    try:
        counts = table_counts(conn)
    finally:
        conn.close()

    logger.info("row counts:")
    for table, count in counts.items():
        logger.info("  %-16s %6d", table, count)

    failures = frames["seeded_failures"]
    logger.info("seeded failures by type:")
    for failure_type, count in failures["failure_type"].value_counts().sort_index().items():
        logger.info("  %-20s %4d", failure_type, count)
    logger.info("warehouse: %s", settings.db_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
