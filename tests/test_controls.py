"""Control fixtures: each control catches its planted failure and ignores clean data."""

from __future__ import annotations

import pandas as pd
import pytest

from partnerrisk.config import DOC_TYPES_WITH_EXPIRY, REQUIRED_DOC_TYPES, get_settings
from partnerrisk.controls import CONTROL_REGISTRY, run_all_controls, sanctions_screen
from partnerrisk.db import build_db, connect
from partnerrisk.review import reset_audit_log
from partnerrisk.textutil import name_similarity


@pytest.fixture()
def settings(tmp_path):
    """Temporary output settings sharing the repository SQL and watchlist."""
    return get_settings(out_dir=tmp_path)


def _frames() -> dict[str, pd.DataFrame]:
    """Three partners: one clean, one carrying every seeded failure, one clean-ish duplicate."""
    partners = pd.DataFrame(
        [
            {
                "partner_id": "P1",
                "legal_name": "Clean Alpha LLC",
                "dba_name": "Clean Alpha",
                "tax_id": "11-1111111",
                "country": "US",
                "region": "West",
                "channel": "authorized_dealer",
                "onboarded_date": "2025-01-01",
                "status": "active",
                "annual_contract_value": 100000.0,
            },
            {
                "partner_id": "P2",
                "legal_name": "Volga Trade Grouppe LLC",
                "dba_name": "Volga Trade Grouppe",
                "tax_id": "22-2222222",
                "country": "US",
                "region": "East",
                "channel": "master_agent",
                "onboarded_date": "2025-01-01",
                "status": "active",
                "annual_contract_value": 500000.0,
            },
            {
                "partner_id": "P3",
                "legal_name": "Clean Beta LLC",
                "dba_name": "Clean Beta",
                "tax_id": "22-2222222",
                "country": "US",
                "region": "Midwest",
                "channel": "retail_kiosk",
                "onboarded_date": "2025-01-01",
                "status": "active",
                "annual_contract_value": 50000.0,
            },
        ]
    )

    docs: list[dict[str, object]] = []
    counter = 1
    for partner_id in ("P1", "P2", "P3"):
        for doc_type in REQUIRED_DOC_TYPES:
            file_state = "received"
            expiry = "2027-01-01" if doc_type in DOC_TYPES_WITH_EXPIRY else None
            if partner_id == "P2" and doc_type == "W9":
                file_state = "missing"
                expiry = None
            if partner_id == "P2" and doc_type == "BUSINESS_LICENSE":
                expiry = "2025-01-01"
            docs.append(
                {
                    "doc_id": f"D{counter:03d}",
                    "partner_id": partner_id,
                    "doc_type": doc_type,
                    "submitted_date": "2025-01-01",
                    "expiry_date": expiry,
                    "raw_text": "" if file_state == "missing" else "synthetic document body",
                    "file_state": file_state,
                }
            )
            counter += 1

    orders = pd.DataFrame(
        [
            {
                "order_id": "ORD001",
                "partner_id": "P1",
                "order_date": "2025-02-01",
                "device_units": 10,
                "amount": 5000.0,
                "created_by_user": "U1",
                "approved_by_user": "U2",
            },
            {
                "order_id": "ORD002",
                "partner_id": "P2",
                "order_date": "2025-02-01",
                "device_units": 20,
                "amount": 20000.0,
                "created_by_user": "U3",
                "approved_by_user": "U3",
            },
            {
                "order_id": "ORD003",
                "partner_id": "P3",
                "order_date": "2025-02-01",
                "device_units": 5,
                "amount": 2500.0,
                "created_by_user": "U4",
                "approved_by_user": "U5",
            },
        ]
    )

    invoices = pd.DataFrame(
        [
            {
                "invoice_id": "INV001",
                "partner_id": "P1",
                "order_id": "ORD001",
                "invoice_date": "2025-02-02",
                "amount": 5000.0,
                "paid_date": "2025-03-01",
                "days_past_due": 0,
            },
            {
                "invoice_id": "INV002",
                "partner_id": "P2",
                "order_id": "ORD002",
                "invoice_date": "2025-02-02",
                "amount": 90000.0,
                "paid_date": None,
                "days_past_due": 90,
            },
            {
                "invoice_id": "INV003",
                "partner_id": "P2",
                "order_id": "ORD002",
                "invoice_date": "2025-02-02",
                "amount": 30000.0,
                "paid_date": None,
                "days_past_due": 75,
            },
            {
                "invoice_id": "INV004",
                "partner_id": "P3",
                "order_id": "ORD003",
                "invoice_date": "2025-02-02",
                "amount": 2500.0,
                "paid_date": "2025-03-01",
                "days_past_due": 0,
            },
        ]
    )

    grants = pd.DataFrame(
        [
            {
                "grant_id": "GR1",
                "partner_id": "P1",
                "user_id": "U1",
                "system": "ORDER_PORTAL",
                "role": "sales_rep",
                "granted_date": "2025-01-05",
                "last_login_date": "2026-03-01",
                "revoked_date": None,
            },
            {
                "grant_id": "GR2",
                "partner_id": "P2",
                "user_id": "U3",
                "system": "INVOICE_HUB",
                "role": "invoice_approver",
                "granted_date": "2024-01-01",
                "last_login_date": None,
                "revoked_date": None,
            },
            {
                "grant_id": "GR3",
                "partner_id": "P3",
                "user_id": "U4",
                "system": "ORDER_PORTAL",
                "role": "order_creator",
                "granted_date": "2025-01-05",
                "last_login_date": "2026-03-01",
                "revoked_date": None,
            },
        ]
    )

    seeded = pd.DataFrame(
        columns=["partner_id", "failure_type", "detail"],
    )
    return {
        "partners": partners,
        "onboarding_docs": pd.DataFrame(docs),
        "orders": orders,
        "invoices": invoices,
        "access_grants": grants,
        "seeded_failures": seeded,
    }


@pytest.fixture()
def warehouse(settings):
    """Built warehouse plus an extraction frame for the name-mismatch control."""
    frames = _frames()
    build_db(frames, settings)
    extractions = pd.DataFrame(
        [
            {
                "partner_id": "P2",
                "doc_id": "D007",
                "doc_type": "BUSINESS_LICENSE",
                "extracted_legal_name": "Volga Distribution Holdings LLC",
                "extracted_tax_id": "22-2222222",
                "extracted_expiry_date": "2025-01-01",
                "signature_present": True,
                "confidence": 0.95,
                "extractor_name": "stub",
                "notes": "test fixture",
                "file_state": "received",
                "source_excerpt": "synthetic",
            },
            {
                "partner_id": "P1",
                "doc_id": "D001",
                "doc_type": "W9",
                "extracted_legal_name": "Clean Alpha LLC",
                "extracted_tax_id": "11-1111111",
                "extracted_expiry_date": None,
                "signature_present": True,
                "confidence": 0.95,
                "extractor_name": "stub",
                "notes": "test fixture",
                "file_state": "received",
                "source_excerpt": "synthetic",
            },
        ]
    )
    return settings, extractions


@pytest.fixture()
def findings(warehouse):
    """Run every control once against the fixture warehouse."""
    settings, extractions = warehouse
    reset_audit_log(settings.audit_log_path)
    conn = connect(settings)
    try:
        return run_all_controls(conn, extractions, settings)
    finally:
        conn.close()


@pytest.mark.parametrize(
    "control_id",
    [
        "CTRL_DOC_MISSING",
        "CTRL_DOC_EXPIRED",
        "CTRL_DUPLICATE_ENTITY",
        "CTRL_SANCTIONS",
        "CTRL_NAME_MISMATCH",
        "CTRL_SOD_CONFLICT",
        "CTRL_DORMANT_ACCESS",
        "CTRL_COLLECTIONS_RISK",
    ],
)
def test_control_detects_positive_and_ignores_clean(findings, control_id) -> None:
    """Every control catches P2 (or P2/P3 for duplicates) and never flags P1."""
    subset = findings[findings["control_id"] == control_id]
    assert not subset.empty, control_id
    assert "P2" in set(subset["partner_id"]), control_id
    assert "P1" not in set(subset["partner_id"]), control_id


def test_finding_shape_and_domains(findings) -> None:
    """Findings carry the documented columns and a registered risk domain."""
    expected = {
        "partner_id",
        "control_id",
        "severity",
        "risk_domain",
        "evidence",
        "evidence_json",
        "detected_at",
    }
    assert expected.issubset(findings.columns)
    assert set(findings["control_id"]) <= set(CONTROL_REGISTRY)
    assert findings["evidence"].str.len().min() > 10


def test_sanctions_threshold_boundary() -> None:
    """A score exactly at the threshold hits; just above it does not."""
    partners = pd.DataFrame(
        [
            {
                "partner_id": "P9",
                "legal_name": "Volga Trade Grouppe LLC",
                "dba_name": "Volga Trade Grouppe",
            }
        ]
    )
    score = name_similarity("Volga Trade Grouppe LLC", "Volga Trade Groupe")
    assert 0.85 <= score < 1.0
    at_threshold = sanctions_screen(partners, "data/watchlist.csv", threshold=score)
    above_threshold = sanctions_screen(partners, "data/watchlist.csv", threshold=score + 0.01)
    assert len(at_threshold) == 1
    assert above_threshold.empty


def test_unknown_control_raises(warehouse) -> None:
    """An unknown control id is a caller error, not a silent no-op."""
    settings, extractions = warehouse
    conn = connect(settings)
    try:
        with pytest.raises(ValueError):
            run_all_controls(conn, extractions, settings, control_ids=["CTRL_NOPE"])
    finally:
        conn.close()


def test_partner_filter_applies(warehouse) -> None:
    """A partner filter restricts every control's output."""
    settings, extractions = warehouse
    conn = connect(settings)
    try:
        filtered = run_all_controls(conn, extractions, settings, partner_ids=["P1"])
    finally:
        conn.close()
    assert filtered.empty
