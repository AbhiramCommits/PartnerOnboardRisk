"""SQLite warehouse construction and query helpers.

The pipeline deliberately uses real SQL for the deterministic controls: it keeps
the evidence close to the data and makes the checks reviewable by an auditor
who does not read Python. This module is the only place that knows how frames
map onto tables.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Settings

logger = logging.getLogger(__name__)

TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "partners": (
        "partner_id",
        "legal_name",
        "dba_name",
        "tax_id",
        "country",
        "region",
        "channel",
        "onboarded_date",
        "status",
        "annual_contract_value",
    ),
    "onboarding_docs": (
        "doc_id",
        "partner_id",
        "doc_type",
        "submitted_date",
        "expiry_date",
        "raw_text",
        "file_state",
    ),
    "orders": (
        "order_id",
        "partner_id",
        "order_date",
        "device_units",
        "amount",
        "created_by_user",
        "approved_by_user",
    ),
    "invoices": (
        "invoice_id",
        "partner_id",
        "order_id",
        "invoice_date",
        "amount",
        "paid_date",
        "days_past_due",
    ),
    "access_grants": (
        "grant_id",
        "partner_id",
        "user_id",
        "system",
        "role",
        "granted_date",
        "last_login_date",
        "revoked_date",
    ),
    "seeded_failures": ("partner_id", "failure_type", "detail"),
}


def _to_bindable(value: Any) -> Any:
    """Convert pandas/numpy scalars into values sqlite3 can bind."""
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, list | dict | tuple):
        return value
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        return value.item()
    return value


def connect(settings: Settings) -> sqlite3.Connection:
    """Open the SQLite warehouse with foreign keys enforced.

    Args:
        settings: Supplies ``db_path``.

    Returns:
        An open connection. The caller owns closing it.
    """
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def build_db(frames: Mapping[str, pd.DataFrame], settings: Settings) -> Path:
    """Create the warehouse from ``sql/schema.sql`` and bulk-load the frames.

    The database is rebuilt from scratch each call so a run never inherits stale
    rows. Rows are inserted with ``executemany`` in table order, which preserves
    foreign-key validity without disabling constraints.

    Args:
        frames: Table-name to DataFrame mapping.
        settings: Supplies schema and database paths.

    Returns:
        The path of the rebuilt database.
    """
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    if settings.db_path.exists():
        settings.db_path.unlink()
    schema_sql = Path(settings.schema_path).read_text(encoding="utf-8")

    conn = connect(settings)
    try:
        conn.executescript(schema_sql)
        for table, columns in TABLE_COLUMNS.items():
            if table not in frames:
                logger.warning("frame %s missing; table left empty", table)
                continue
            frame = frames[table]
            missing = [c for c in columns if c not in frame.columns]
            if missing:
                raise ValueError(f"{table} missing required columns: {missing}")
            rows = [
                tuple(_to_bindable(v) for v in row)
                for row in frame[list(columns)].itertuples(index=False, name=None)
            ]
            placeholders = ",".join("?" for _ in columns)
            conn.executemany(
                f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                rows,
            )
            logger.info("loaded %d rows into %s", len(rows), table)
        conn.commit()
    finally:
        conn.close()
    logger.info("warehouse built at %s", settings.db_path)
    return settings.db_path


def query(
    sql_text_or_path: str | Path,
    conn: sqlite3.Connection,
    params: Mapping[str, Any] | None = None,
) -> pd.DataFrame:
    """Run SQL text or a ``.sql`` file and return a DataFrame.

    Args:
        sql_text_or_path: SQL string, or a path to a ``.sql`` file.
        conn: Open warehouse connection.
        params: Optional named parameters (``:name`` placeholders).

    Returns:
        Query results with column names preserved.
    """
    if isinstance(sql_text_or_path, Path) or (
        isinstance(sql_text_or_path, str)
        and "\n" not in sql_text_or_path
        and sql_text_or_path.strip().lower().endswith(".sql")
    ):
        path = Path(sql_text_or_path)
        sql = path.read_text(encoding="utf-8")
    else:
        sql = str(sql_text_or_path)
    return pd.read_sql_query(sql, conn, params=dict(params or {}))


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return row counts for every warehouse table (useful for smoke checks)."""
    counts: dict[str, int] = {}
    for table in TABLE_COLUMNS:
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    return counts
