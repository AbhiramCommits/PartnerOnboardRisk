"""AWS Lambda-style entry point for the control-check job.

The handler is a plain function with no AWS SDK import at module load, so the
same code runs locally, in CI and in Lambda. The warehouse and extraction file
are read from paths in the environment; a production deployment would point them
at an EFS mount (SQLite) or swap ``db.py`` for a warehouse client.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Settings, get_settings
from .controls import CONTROL_REGISTRY, run_all_controls
from .db import connect
from .review import AuditWriter

logger = logging.getLogger(__name__)

_EXTRACTION_COLUMNS = [
    "partner_id",
    "doc_id",
    "doc_type",
    "extracted_legal_name",
    "extracted_tax_id",
    "extracted_expiry_date",
    "signature_present",
    "confidence",
    "extractor_name",
    "notes",
    "file_state",
    "source_excerpt",
]


def _settings_from_env() -> Settings:
    """Build settings from environment overrides used by the Lambda runtime."""
    overrides: dict[str, Any] = {}
    out_dir = os.environ.get("PARTNERRISK_OUT_DIR")
    db_path = os.environ.get("PARTNERRISK_DB_PATH")
    if out_dir:
        overrides["out_dir"] = Path(out_dir)
    if db_path:
        overrides["db_path"] = Path(db_path)
    return get_settings(**overrides)


def _load_extractions(settings: Settings) -> pd.DataFrame:
    """Load prior extraction output, or return an empty frame when absent."""
    path = settings.extractions_path
    if path.exists():
        frame = pd.read_csv(path)
        for column in _EXTRACTION_COLUMNS:
            if column not in frame.columns:
                frame[column] = None
        return frame
    logger.warning("no extractions file at %s; name-mismatch control will be empty", path)
    return pd.DataFrame(columns=_EXTRACTION_COLUMNS)


def lambda_handler(event: dict[str, Any] | None, context: Any = None) -> dict[str, Any]:
    """Run control checks in a serverless request.

    Event shape::

        {"control_ids": ["CTRL_DOC_MISSING"], "partner_ids": ["P0001"]}

    Both keys are optional; omitting them runs every control for every partner.

    Args:
        event: Request payload.
        context: Lambda runtime context (unused; accepted for compatibility).

    Returns:
        A JSON-serialisable summary with ``statusCode``, total findings,
        per-control counts and wall-clock duration.
    """
    started = time.perf_counter()
    event = event or {}
    try:
        settings = _settings_from_env()
        if not settings.db_path.exists():
            return {
                "statusCode": 500,
                "error": f"warehouse not found at {settings.db_path}",
                "findings": 0,
                "by_control": {},
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            }

        control_ids = event.get("control_ids") or list(CONTROL_REGISTRY)
        partner_ids = event.get("partner_ids")
        if partner_ids:
            partner_ids = [str(pid) for pid in partner_ids]

        conn = connect(settings)
        try:
            partners_scanned = (
                len(partner_ids)
                if partner_ids
                else int(conn.execute("SELECT COUNT(*) FROM partners").fetchone()[0])
            )
            findings = run_all_controls(
                conn,
                _load_extractions(settings),
                settings,
                control_ids=control_ids,
                partner_ids=partner_ids,
                audit_writer=AuditWriter(settings.audit_log_path, settings),
            )
        finally:
            conn.close()

        by_control = {
            control_id: int(
                (findings["control_id"] == control_id).sum() if not findings.empty else 0
            )
            for control_id in control_ids
        }
        return {
            "statusCode": 200,
            "findings": int(len(findings)),
            "by_control": by_control,
            "partners_scanned": partners_scanned,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        }
    except Exception as exc:  # noqa: BLE001 - handler must return a serialisable error
        logger.exception("control run failed")
        return {
            "statusCode": 500,
            "error": f"{type(exc).__name__}: {exc}",
            "findings": 0,
            "by_control": {},
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        }
