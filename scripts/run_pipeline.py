#!/usr/bin/env python
"""Run the complete PartnerOnboardRisk pipeline and print headline metrics.

Business purpose: one command a reviewer can run to reproduce every artifact and
the business case, from synthetic data through the audit log and impact report.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from partnerrisk.config import get_settings  # noqa: E402
from partnerrisk.logging_utils import setup_logging  # noqa: E402
from partnerrisk.pipeline import pipeline_summary, run_pipeline  # noqa: E402

logger = logging.getLogger("run_pipeline")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Generate synthetic partner data, extract documents, route the human queue, "
            "run controls, score risk, measure baseline-vs-automated impact and write artifacts."
        )
    )
    parser.add_argument(
        "--extractor",
        choices=["stub", "llm"],
        default="stub",
        help="Extraction engine; llm needs OPENAI_API_KEY; the stub reads what the model fails on",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Regenerate the synthetic population instead of reusing existing CSV copies",
    )
    parser.add_argument("--n-partners", type=int, default=None, help="Override population size")
    parser.add_argument("--out-dir", type=Path, default=None, help="Override output directory")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args(argv)

    setup_logging("DEBUG" if args.verbose else "INFO")
    overrides: dict[str, object] = {}
    if args.n_partners is not None:
        overrides["n_partners"] = args.n_partners
    if args.out_dir is not None:
        overrides["out_dir"] = args.out_dir
    settings = get_settings(**overrides)

    result = run_pipeline(settings, extractor_name=args.extractor, fresh=args.fresh)
    summary = pipeline_summary(result)
    for line in summary:
        print(line)  # noqa: T201 - final human-readable summary block
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
