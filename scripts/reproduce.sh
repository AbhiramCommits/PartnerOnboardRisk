#!/usr/bin/env bash
# Reproduce every artifact from a clean checkout and print the headline metrics.
# Usage: bash scripts/reproduce.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON_BIN="${PYTHON_BIN:-python3.11}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  PYTHON_BIN=python3
fi

if [ ! -d .venv ]; then
  "$PYTHON_BIN" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt

python -m ruff check .
python -m pytest -q
python scripts/run_pipeline.py --fresh
python scripts/build_findings_pack.py

python - <<'PY'
import json
from pathlib import Path

metrics = json.loads(Path("out/impact_metrics.json").read_text(encoding="utf-8"))
baseline = metrics["baseline"]
automated = metrics["automated"]
print("")
print("=== Reproduced headline metrics ===")
print(f"Partners: {metrics['population']} | seeded failure pairs: {metrics['seeded_failures']}")
print(f"Recall: manual {baseline['recall'] * 100:.1f}% -> automated {automated['recall'] * 100:.1f}%")
print(f"Precision: manual {baseline['precision'] * 100:.1f}% -> automated {automated['precision'] * 100:.1f}%")
print(f"Cases the sample missed: {metrics['exceptions_caught_manual_missed']} across {len(metrics['exception_partner_ids'])} partners")
print(f"Reviewer minutes saved: {metrics['manual_review_minutes_saved']:,.0f} ({metrics['manual_review_minutes_saved_pct']:.1f}%)")
print(f"Cycle-time reduction: {metrics['cycle_time_reduction_pct']:.2f}%")
print(f"Exception queue: {metrics['exception_queue_size']} items ({metrics['exception_queue_pct_of_population']:.2f}% of partners)")
print(f"Audit entries: {metrics['audit_entries']}")
print("Artifacts: out/risk_register.csv, out/exception_queue.csv, out/audit_log.jsonl,")
print("           out/impact_metrics.json, out/control_matrix.xlsx, out/findings_pack.xlsx,")
print("           out/executive_summary.pptx")
PY
