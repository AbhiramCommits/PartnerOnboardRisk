"""Tests for review routing, the exception queue and the audit log."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from partnerrisk.config import get_settings
from partnerrisk.extract import StubExtractor, extract_all
from partnerrisk.review import (
    AUTO_ACCEPT,
    AUTO_REJECT,
    NEEDS_HUMAN_REVIEW,
    AuditWriter,
    record_review_decision,
    reset_audit_log,
    route,
    verify_audit_log,
    write_exception_queue,
)

GOOD_W9 = (
    "IRS Form W-9.\n"
    "Taxpayer name: {name}\n"
    "Taxpayer identification number: 42-1234567\n"
    "Signed by: Dana Whitfield\n"
    "Date: 2025-02-03"
)


@pytest.fixture()
def settings(tmp_path):
    """Settings rooted in a temporary output directory."""
    return get_settings(out_dir=tmp_path)


def _docs() -> pd.DataFrame:
    """Six documents covering clean, mismatch, sanctioned, duplicate, illegible and missing."""
    rows = [
        {
            "doc_id": "D1",
            "partner_id": "P1",
            "doc_type": "W9",
            "raw_text": GOOD_W9.format(name="Cobalt Ridge Telecom LLC"),
            "file_state": "received",
        },
        {
            "doc_id": "D2",
            "partner_id": "P2",
            "doc_type": "W9",
            "raw_text": GOOD_W9.format(name="Cobalt Ridge Telecom & Sons LLC"),
            "file_state": "received",
        },
        {
            "doc_id": "D3",
            "partner_id": "P3",
            "doc_type": "W9",
            "raw_text": GOOD_W9.format(name="Volga Trade Grouppe LLC"),
            "file_state": "received",
        },
        {
            "doc_id": "D4",
            "partner_id": "P4",
            "doc_type": "W9",
            "raw_text": GOOD_W9.format(name="Juniper Field Wireless Corp."),
            "file_state": "received",
        },
        {
            "doc_id": "D5",
            "partner_id": "P5",
            "doc_type": "W9",
            "raw_text": "Scan quality: ILLEGIBLE.",
            "file_state": "illegible",
        },
        {
            "doc_id": "D6",
            "partner_id": "P6",
            "doc_type": "W9",
            "raw_text": "",
            "file_state": "missing",
        },
    ]
    return pd.DataFrame(rows)


def _partners() -> pd.DataFrame:
    """Partner records matching the fixture documents."""
    names = {
        "P1": "Cobalt Ridge Telecom LLC",
        "P2": "Cobalt Ridge Telecom LLC",
        "P3": "Volga Trade Grouppe LLC",
        "P4": "Juniper Field Wireless Corp.",
        "P5": "Granite Hollow Networks Ltd.",
        "P6": "Cedar Point Telecom LLC",
    }
    return pd.DataFrame(
        {
            "partner_id": list(names),
            "legal_name": list(names.values()),
            "dba_name": list(names.values()),
        }
    )


def _flags() -> pd.DataFrame:
    """Partner-level sanctions and duplicate signals for P3 and P4."""
    return pd.DataFrame(
        [
            {
                "partner_id": "P3",
                "sanctions_signal": True,
                "sanctions_evidence": "legal_name matched watchlist 'Volga Trade Groupe' (0.97)",
                "duplicate_signal": False,
                "duplicate_evidence": "",
            },
            {
                "partner_id": "P4",
                "sanctions_signal": False,
                "sanctions_evidence": "",
                "duplicate_signal": True,
                "duplicate_evidence": "Duplicate of partner P12 (shared tax_id 11-7654321)",
            },
        ]
    )


def test_route_dispositions(settings) -> None:
    """Each rule produces the documented disposition and reason."""
    reset_audit_log(settings.audit_log_path)
    extractions = extract_all(_docs(), StubExtractor())
    routed = route(extractions, settings, partners_df=_partners(), flags_df=_flags())

    by_partner = routed.set_index("partner_id")
    assert by_partner.loc["P1", "disposition"] == AUTO_ACCEPT
    assert by_partner.loc["P2", "issue"] == "NAME_MISMATCH"
    assert by_partner.loc["P3", "issue"] == "SANCTIONS_SIGNAL"
    assert by_partner.loc["P4", "issue"] == "DUPLICATE_SIGNAL"
    assert by_partner.loc["P5", "issue"] == "MISSING_FIELD"
    assert by_partner.loc["P6", "disposition"] == AUTO_REJECT
    assert by_partner.loc["P6", "human_required"] == False  # noqa: E712


def test_no_sanctions_or_duplicate_or_mismatch_auto_accepts(settings) -> None:
    """High-risk signals always reach a human, even with high confidence."""
    reset_audit_log(settings.audit_log_path)
    routed = route(
        extract_all(_docs(), StubExtractor()),
        settings,
        partners_df=_partners(),
        flags_df=_flags(),
    )
    risky = routed[routed["issue"].isin(["SANCTIONS_SIGNAL", "DUPLICATE_SIGNAL", "NAME_MISMATCH"])]
    assert len(risky) == 3
    assert set(risky["disposition"]) == {NEEDS_HUMAN_REVIEW}


def test_queue_has_reviewer_columns_and_priority_order(settings) -> None:
    """The queue is ordered by priority and leaves reviewer fields blank."""
    reset_audit_log(settings.audit_log_path)
    routed = route(
        extract_all(_docs(), StubExtractor()),
        settings,
        partners_df=_partners(),
        flags_df=_flags(),
    )
    queue = write_exception_queue(routed, settings)
    assert list(queue["priority"]) == sorted(queue["priority"])
    for column in (
        "partner_id",
        "doc_id",
        "issue",
        "evidence",
        "confidence",
        "suggested_action",
        "reviewer_decision",
        "reviewer_notes",
    ):
        assert column in queue.columns
    assert (queue["reviewer_decision"].fillna("") == "").all()
    assert len(queue) == 4


def test_audit_log_one_entry_per_decision(settings) -> None:
    """Routing writes exactly one audit entry per extraction and verifies cleanly."""
    reset_audit_log(settings.audit_log_path)
    docs = _docs()
    extractions = extract_all(docs, StubExtractor())
    routed = route(extractions, settings, partners_df=_partners(), flags_df=_flags())
    summary = verify_audit_log(settings.audit_log_path, expected_count=len(extractions))
    assert summary["entries"] == len(docs)
    assert routed["disposition"].notna().all()

    lines = settings.audit_log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == len(docs)
    first = json.loads(lines[0])
    assert first["action"] == "extraction_route"
    assert len(first["input_hash"]) == 64


def test_verify_audit_log_detects_gap(settings) -> None:
    """A missing sequence number is reported instead of silently accepted."""
    writer = AuditWriter(settings.audit_log_path, settings)
    writer.append(
        actor="automation:stub",
        action="extraction_route",
        decision=AUTO_ACCEPT,
        reason="ok",
        human_required=False,
        payload={"doc_id": "D1"},
    )
    writer.append(
        actor="automation:stub",
        action="extraction_route",
        decision=AUTO_ACCEPT,
        reason="ok",
        human_required=False,
        payload={"doc_id": "D2"},
    )
    lines = settings.audit_log_path.read_text(encoding="utf-8").splitlines()
    second = json.loads(lines[1])
    second["seq"] = 5
    settings.audit_log_path.write_text("\n".join([lines[0], json.dumps(second)]) + "\n")
    with pytest.raises(ValueError, match="sequence gap"):
        verify_audit_log(settings.audit_log_path)


def test_record_review_decision_appends_and_updates_queue(settings) -> None:
    """A reviewer action is auditable and reflected in the queue CSV."""
    reset_audit_log(settings.audit_log_path)
    routed = route(
        extract_all(_docs(), StubExtractor()),
        settings,
        partners_df=_partners(),
        flags_df=_flags(),
    )
    write_exception_queue(routed, settings)
    record = record_review_decision(
        settings, "P3", "D3", "SANCTIONS_SIGNAL", "ESCALATE", "Sent to compliance"
    )
    assert record["actor"] == "human:reviewer"
    summary = verify_audit_log(settings.audit_log_path)
    assert summary["entries"] == len(_docs()) + 1
    queue = pd.read_csv(settings.exception_queue_path)
    row = queue[(queue["partner_id"] == "P3") & (queue["doc_id"] == "D3")].iloc[0]
    assert row["reviewer_decision"] == "ESCALATE"
    assert row["reviewer_notes"] == "Sent to compliance"

    with pytest.raises(ValueError):
        record_review_decision(settings, "P3", "D3", "SANCTIONS_SIGNAL", "MAYBE")
