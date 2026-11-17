"""Automated control checks across the partner lifecycle.

Deterministic controls run as SQL in the warehouse. Fuzzy controls (sanctions
screening, legal-name agreement) run in Python because string similarity is not
a good fit for SQLite. Every finding is written to the audit log, and every
finding carries a human-readable evidence sentence plus structured evidence.

Design rule: a control never mutates data. It reports, and the human-review
queue decides.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Settings
from .db import query
from .review import AuditWriter
from .screening import sanctions_screen as _sanctions_screen_py
from .textutil import name_similarity, normalize_name

logger = logging.getLogger(__name__)

__all__ = [
    "CONTROL_REGISTRY",
    "Control",
    "name_similarity",
    "run_all_controls",
    "sanctions_screen",
]


@dataclass(frozen=True)
class Control:
    """Metadata and execution binding for one automated control."""

    control_id: str
    title: str
    control_objective: str
    check: str
    severity_weight: float
    risk_domain: str
    lifecycle_stage: str
    check_type: str
    frequency: str
    data_source: str
    owner_role: str

    @property
    def is_sql(self) -> bool:
        """Whether the control executes a SQL file rather than Python."""
        return self.check.endswith(".sql")


CONTROL_REGISTRY: dict[str, Control] = {
    "CTRL_DOC_MISSING": Control(
        control_id="CTRL_DOC_MISSING",
        title="Required onboarding documents present",
        control_objective=(
            "Prevent activation of a partner whose W-9, licence, insurance certificate, "
            "signed dealer agreement or bank letter is absent."
        ),
        check="controls_missing_docs.sql",
        severity_weight=6.0,
        risk_domain="Documentation",
        lifecycle_stage="Onboarding",
        check_type="Automated+Human Review",
        frequency="Daily",
        data_source="onboarding_docs",
        owner_role="Onboarding Operations",
    ),
    "CTRL_DOC_EXPIRED": Control(
        control_id="CTRL_DOC_EXPIRED",
        title="Onboarding documents unexpired",
        control_objective=(
            "Prevent a partner trading on a lapsed licence or insurance certificate, "
            "which exposes the business to regulatory and liability loss."
        ),
        check="controls_expired_docs.sql",
        severity_weight=3.0,
        risk_domain="Documentation",
        lifecycle_stage="Onboarding",
        check_type="Automated",
        frequency="Daily",
        data_source="onboarding_docs",
        owner_role="Onboarding Operations",
    ),
    "CTRL_NAME_MISMATCH": Control(
        control_id="CTRL_NAME_MISMATCH",
        title="Document legal name agrees with partner master",
        control_objective=(
            "Catch typo, alias and altered-name submissions before they become an "
            "unverifiable vendor record or a payment-diversion route."
        ),
        check="check_name_mismatch",
        severity_weight=6.0,
        risk_domain="Vendor_Integrity",
        lifecycle_stage="Onboarding",
        check_type="Automated+Human Review",
        frequency="Daily",
        data_source="onboarding_docs, partners",
        owner_role="Vendor Compliance",
    ),
    "CTRL_DUPLICATE_ENTITY": Control(
        control_id="CTRL_DUPLICATE_ENTITY",
        title="No duplicate partner entity",
        control_objective=(
            "Stop a second record for the same legal entity, which splits credit exposure "
            "and lets a partner double-dip commissions or credit limits."
        ),
        check="controls_duplicate_entities.sql",
        severity_weight=6.0,
        risk_domain="Vendor_Integrity",
        lifecycle_stage="Onboarding",
        check_type="Automated+Human Review",
        frequency="Daily",
        data_source="partners",
        owner_role="Vendor Compliance",
    ),
    "CTRL_SANCTIONS": Control(
        control_id="CTRL_SANCTIONS",
        title="Sanctions and watchlist screening",
        control_objective=(
            "Screen legal and DBA names against the watchlist so the business does not "
            "onboard a restricted counterparty."
        ),
        check="check_sanctions",
        severity_weight=10.0,
        risk_domain="Vendor_Integrity",
        lifecycle_stage="Onboarding",
        check_type="Automated+Human Review",
        frequency="Daily and on every name change",
        data_source="partners, data/watchlist.csv",
        owner_role="Compliance",
    ),
    "CTRL_SOD_CONFLICT": Control(
        control_id="CTRL_SOD_CONFLICT",
        title="Segregation of duties in ordering",
        control_objective=(
            "Prevent one person from creating and approving an order, or from holding both "
            "order-entry and invoice-approval roles, which enables fictitious orders."
        ),
        check="controls_sod_conflicts.sql",
        severity_weight=6.0,
        risk_domain="Access",
        lifecycle_stage="Ordering",
        check_type="Automated",
        frequency="Daily",
        data_source="orders, access_grants",
        owner_role="Internal Controls",
    ),
    "CTRL_DORMANT_ACCESS": Control(
        control_id="CTRL_DORMANT_ACCESS",
        title="No dormant active access",
        control_objective=(
            "Remove or review active system access that has not been used for 90 days, "
            "shrinking the account-takeover and insider-risk surface."
        ),
        check="controls_dormant_access.sql",
        severity_weight=6.0,
        risk_domain="Access",
        lifecycle_stage="Ordering",
        check_type="Automated",
        frequency="Weekly",
        data_source="access_grants",
        owner_role="Identity & Access Management",
    ),
    "CTRL_COLLECTIONS_RISK": Control(
        control_id="CTRL_COLLECTIONS_RISK",
        title="Concentrated overdue receivables",
        control_objective=(
            "Flag partners whose unpaid invoices are more than 60 days past due so credit "
            "and collections act before the exposure grows."
        ),
        check="controls_collections_risk.sql",
        severity_weight=6.0,
        risk_domain="Financial",
        lifecycle_stage="Collections",
        check_type="Automated",
        frequency="Daily",
        data_source="invoices",
        owner_role="Credit & Collections",
    ),
}


def sanctions_screen(
    partners_df: pd.DataFrame,
    watchlist_path: str | Path,
    threshold: float = 0.85,
) -> pd.DataFrame:
    """Screen partner names against the synthetic watchlist.

    Thin public wrapper around :func:`partnerrisk.screening.sanctions_screen`
    so the control layer owns the documented threshold. A similarity exactly at
    the threshold is a hit.

    Args:
        partners_df: Partner records.
        watchlist_path: Watchlist CSV (fabricated data).
        threshold: ``SequenceMatcher`` similarity threshold.

    Returns:
        One row per hit.
    """
    return _sanctions_screen_py(partners_df, watchlist_path, threshold)


def _sql_rows(control: Control, conn: Any, settings: Settings) -> pd.DataFrame:
    """Execute a control's SQL file and return its raw rows."""
    sql_path = Path(settings.sql_dir) / control.check
    frame = query(
        sql_path,
        conn,
        params={"analysis_date": settings.analysis_date},
    )
    if frame.empty:
        return pd.DataFrame(columns=["partner_id", "control_id", "severity", "evidence_json"])
    return frame


def _sanctions_rows(partners_df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Build findings rows from the sanctions screen."""
    hits = sanctions_screen(partners_df, settings.watchlist_path, settings.sanctions_threshold)
    rows: list[dict[str, str]] = []
    for hit in hits.to_dict(orient="records"):
        evidence = {
            "matched_entity": hit["matched_entity"],
            "matched_field": hit["matched_field"],
            "partner_name": hit["partner_name"],
            "score": float(hit["score"]),
        }
        rows.append(
            {
                "partner_id": str(hit["partner_id"]),
                "control_id": "CTRL_SANCTIONS",
                "severity": "Critical",
                "evidence_json": json.dumps(evidence, sort_keys=True),
            }
        )
    return pd.DataFrame(rows, columns=["partner_id", "control_id", "severity", "evidence_json"])


def _text(value: Any) -> str:
    """Return a clean string, treating NaN/None as empty."""
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    return str(value).strip()


def _name_mismatch_rows(
    extractions_df: pd.DataFrame,
    partners_df: pd.DataFrame,
    settings: Settings,
) -> pd.DataFrame:
    """Build findings rows where an extracted legal name disagrees with the master."""
    if extractions_df.empty or partners_df.empty:
        return pd.DataFrame(columns=["partner_id", "control_id", "severity", "evidence_json"])

    names = partners_df[["partner_id", "legal_name"]].rename(columns={"legal_name": "master_name"})
    merged = extractions_df.merge(names, on="partner_id", how="left")
    rows: list[dict[str, str]] = []
    for row in merged.to_dict(orient="records"):
        extracted = _text(row.get("extracted_legal_name"))
        master = _text(row.get("master_name"))
        if not extracted or not master:
            continue
        similarity = name_similarity(extracted, master)
        if similarity >= settings.name_match_threshold:
            continue
        evidence = {
            "doc_id": str(row["doc_id"]),
            "doc_type": str(row["doc_type"]),
            "extracted_name": extracted,
            "partner_record_name": master,
            "similarity": similarity,
            "threshold": settings.name_match_threshold,
        }
        rows.append(
            {
                "partner_id": str(row["partner_id"]),
                "control_id": "CTRL_NAME_MISMATCH",
                "severity": "High",
                "evidence_json": json.dumps(evidence, sort_keys=True),
            }
        )
    return pd.DataFrame(rows, columns=["partner_id", "control_id", "severity", "evidence_json"])


def _evidence_sentence(
    control: Control,
    partner_id: str,
    evidence: dict[str, Any],
) -> str:
    """Turn structured evidence into a sentence a non-technical reviewer can cite."""
    if control.control_id == "CTRL_DOC_MISSING":
        doc_type = evidence.get("doc_type", "document")
        state = evidence.get("file_state", "missing")
        return f"Required onboarding document {doc_type} is {state} for partner {partner_id}."
    if control.control_id == "CTRL_DOC_EXPIRED":
        return (
            f"Document {evidence.get('doc_type')} expired on {evidence.get('expiry_date')}, "
            f"{evidence.get('days_expired')} days before the analysis date."
        )
    if control.control_id == "CTRL_DUPLICATE_ENTITY":
        return (
            f"Partner {partner_id} duplicates {evidence.get('duplicate_of')} "
            f"(matched on {evidence.get('matched_on')}, tax id {evidence.get('tax_id')})."
        )
    if control.control_id == "CTRL_SANCTIONS":
        return (
            f"Partner name '{evidence.get('partner_name')}' "
            f"(field {evidence.get('matched_field')}) close-matches watchlist entry "
            f"'{evidence.get('matched_entity')}' "
            f"with similarity {float(evidence.get('score', 0)):.2f}."
        )
    if control.control_id == "CTRL_NAME_MISMATCH":
        return (
            f"Document {evidence.get('doc_id')} ({evidence.get('doc_type')}) extracts "
            f"'{evidence.get('extracted_name')}' but the partner record is "
            f"'{evidence.get('partner_record_name')}' (similarity "
            f"{float(evidence.get('similarity', 0)):.2f})."
        )
    if control.control_id == "CTRL_SOD_CONFLICT":
        if evidence.get("rule") == "same_user_create_approve":
            return (
                f"Order {evidence.get('order_id')} was created and approved by the same user "
                f"{evidence.get('user_id')}."
            )
        roles = " and ".join(evidence.get("roles", []))
        return f"User {evidence.get('user_id')} holds conflicting roles {roles}."
    if control.control_id == "CTRL_DORMANT_ACCESS":
        login = evidence.get("last_login_date", "never")
        return (
            f"Active {evidence.get('system')} grant for user {evidence.get('user_id')} "
            f"last used {login} ({evidence.get('days_inactive')} days inactive)."
        )
    if control.control_id == "CTRL_COLLECTIONS_RISK":
        return (
            f"{evidence.get('overdue_invoices')} invoices totalling "
            f"${float(evidence.get('overdue_amount', 0)):,.2f} are more than 60 days past due "
            f"(oldest {evidence.get('max_days_past_due')} days)."
        )
    return f"{control.title} finding for partner {partner_id}."


def run_all_controls(
    conn: Any,
    extractions_df: pd.DataFrame,
    settings: Settings,
    control_ids: list[str] | None = None,
    partner_ids: list[str] | None = None,
    audit_writer: AuditWriter | None = None,
) -> pd.DataFrame:
    """Run the requested controls and return a findings frame.

    Args:
        conn: Open SQLite warehouse connection.
        extractions_df: Extraction results used by the name-agreement control.
        settings: Thresholds, paths and deterministic clock.
        control_ids: Subset of control ids to run; defaults to all.
        partner_ids: Optional partner filter applied after each control.
        audit_writer: Reuse an existing audit writer when provided.

    Returns:
        Findings with ``partner_id``, ``control_id``, ``severity``,
        ``risk_domain``, ``evidence``, ``evidence_json`` and ``detected_at``.

    Raises:
        ValueError: If an unknown control id is requested.
    """
    selected = control_ids or list(CONTROL_REGISTRY)
    unknown = [control_id for control_id in selected if control_id not in CONTROL_REGISTRY]
    if unknown:
        raise ValueError(f"unknown control ids: {unknown}")

    partners_df = query("SELECT * FROM partners", conn)
    writer = audit_writer or AuditWriter(settings.audit_log_path, settings)
    findings: list[dict[str, Any]] = []

    for control_id in selected:
        control = CONTROL_REGISTRY[control_id]
        if control.is_sql:
            raw = _sql_rows(control, conn, settings)
        elif control.control_id == "CTRL_SANCTIONS":
            raw = _sanctions_rows(partners_df, settings)
        elif control.control_id == "CTRL_NAME_MISMATCH":
            raw = _name_mismatch_rows(extractions_df, partners_df, settings)
        else:  # pragma: no cover - registry guard
            raise ValueError(f"control {control_id} has no implementation")

        if raw.empty:
            logger.info("%s: 0 findings", control_id)
            continue

        raw = raw.drop_duplicates(subset=["partner_id", "control_id", "evidence_json"])
        if partner_ids is not None:
            raw = raw[raw["partner_id"].isin(partner_ids)]

        for row in raw.to_dict(orient="records"):
            try:
                evidence = json.loads(row["evidence_json"])
            except (TypeError, json.JSONDecodeError):  # pragma: no cover - defensive
                evidence = {"raw": row["evidence_json"]}
            partner_id = str(row["partner_id"])
            sentence = _evidence_sentence(control, partner_id, evidence)
            detected_at = datetime.fromisoformat(settings.clock_start).isoformat()
            findings.append(
                {
                    "partner_id": partner_id,
                    "control_id": control_id,
                    "severity": str(row["severity"]),
                    "risk_domain": control.risk_domain,
                    "evidence": sentence,
                    "evidence_json": row["evidence_json"],
                    "detected_at": detected_at,
                }
            )
            writer.append(
                actor=f"rule:{control_id}",
                action="control_finding",
                decision=str(row["severity"]),
                reason=sentence,
                human_required="Human Review" in control.check_type,
                payload={
                    "partner_id": partner_id,
                    "control_id": control_id,
                    "evidence": evidence,
                },
                partner_id=partner_id,
                control_id=control_id,
            )
        logger.info("%s: %d findings", control_id, len(raw))

    columns = [
        "partner_id",
        "control_id",
        "severity",
        "risk_domain",
        "evidence",
        "evidence_json",
        "detected_at",
    ]
    result = pd.DataFrame(findings, columns=columns)
    logger.info("controls complete: %d findings across %d controls", len(result), len(selected))
    return result


def is_normalized_name_match(left: str, right: str) -> bool:
    """Return True when two names normalise to the same comparison key."""
    return bool(normalize_name(left)) and normalize_name(left) == normalize_name(right)
