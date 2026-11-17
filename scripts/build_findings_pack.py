#!/usr/bin/env python
"""Build the reviewer findings pack from pipeline artifacts.

Business purpose: turn the pipeline's CSV/JSON output into the control matrix,
Excel workbook and executive slide deck a non-technical reviewer can read.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.findings_pack import build_all  # noqa: E402
from partnerrisk.logging_utils import setup_logging  # noqa: E402

logger = logging.getLogger("build_findings_pack")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Build out/control_matrix.xlsx|md, out/findings_pack.xlsx and "
            "out/executive_summary.pptx from an existing pipeline run."
        )
    )
    parser.add_argument("--out-dir", type=Path, default=None, help="Override output directory")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    setup_logging("DEBUG" if args.verbose else "INFO")
    settings = get_settings(out_dir=args.out_dir) if args.out_dir else get_settings()

    artifacts = build_all(settings)
    for name, path in artifacts.items():
        logger.info("%-24s %s", name, path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
