#!/usr/bin/env bash
# Run the quality gate and rebuild every artifact.
# Usage: bash scripts/run_all.sh   (from the repository root, venv activated)
set -euo pipefail

python -m ruff check .
python -m pytest -q
python scripts/run_pipeline.py --fresh
python scripts/build_findings_pack.py
echo "All checks passed; artifacts are in out/."
