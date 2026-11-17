"""Human-in-the-loop review routing and the append-only audit log.

Automation is only trustworthy if a person can see what it decided and why. This
module turns extraction results into three dispositions, builds a reviewer-ready
exception queue, and records every automated decision as a hash-stamped JSONL
entry. The log's deterministic clock exists so tests and repeat runs are
byte-identical; a production deployment would inject the real clock instead.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from .config import Settings
from .extract import required_fields
from .textutil import name_similarity

logger = logging.getLogger(__name__)

AUTO_ACCEPT = "AUTO_ACCEPT"
AUTO_REJECT = "AUTO_REJECT"
NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"

ISSUE_PRIORITY: dict[str, int] = {
    "SANCTIONS_SIGNAL": 1,
    "DUPLICATE_SIGNAL": 2,
    "NAME_MISMATCH": 3,
    "DOCUMENT_NOT_PROVIDED": 4,
    "MISSING_FIELD": 5,
    "LOW_CONFIDENCE": 6,
}

SUGGESTED_ACTIONS: dict[str, str] = {
    "SANCTIONS_SIGNAL": "Escalate to compliance; do not activate until cleared",
    "DUPLICATE_SIGNAL": "Verify entity identity and merge or close the duplicate record",
    "NAME_MISMATCH": "Obtain a corrected document or document the alias/typo",
    "DOCUMENT_NOT_PROVIDED": "Request the missing document from the partner",
    "MISSING_FIELD": "Request a legible, complete re-submission",
    "LOW_CONFIDENCE": "Compare the document against the partner record and confirm fields",
}

REQUIRED_AUDIT_KEYS = (
    "seq",
    "timestamp",
    "actor",
    "action",
    "decision",
    "reason",
    "human_required",
    "input_hash",
)


def _jsonable(value: Any) -> Any:
    """Convert numpy/pandas scalars so JSON serialisation is stable."""
    if hasattr(value, "item") and not isinstance(value, str | bytes):
        try:
            return value.item()
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return str(value)
    if isinstance(value, float) and value != value:  # NaN
        return None
    return value


class AuditWriter:
    """Append-only JSONL writer with deterministic timestamps and sequence ids."""

    def __init__(self, path: str | Path, settings: Settings) -> None:
        """Open the log for appending and continue its sequence.

        Args:
            path: JSONL file path; parent directories are created.
            settings: Supplies the deterministic clock origin and step.
        """
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.settings = settings
        self._count = 0
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as handle:
                self._count = sum(1 for line in handle if line.strip())
        self._origin = datetime.fromisoformat(settings.clock_start)

    @property
    def count(self) -> int:
        """Number of entries written so far (including pre-existing lines)."""
        return self._count

    def append(
        self,
        *,
        actor: str,
        action: str,
        decision: str,
        reason: str,
        human_required: bool,
        payload: Mapping[str, Any] | None = None,
        partner_id: str = "",
        doc_id: str = "",
        control_id: str = "",
    ) -> dict[str, Any]:
        """Append one audit record and return it.

        Args:
            actor: ``automation:<extractor>``, ``rule:<rule id>`` or ``human:<role>``.
            action: What kind of event this is (``extraction_route``, ``control_finding``).
            decision: Machine-readable decision or finding severity.
            reason: Human-readable explanation.
            human_required: Whether a person must act.
            payload: Values that are hashed to make the input tamper-evident.
            partner_id: Related partner, for filtering the log.
            doc_id: Related document, when applicable.
            control_id: Related control, when applicable.

        Returns:
            The record that was written.
        """
        serialised = json.dumps(
            {k: _jsonable(v) for k, v in (payload or {}).items()},
            sort_keys=True,
            default=str,
        )
        record = {
            "seq": self._count + 1,
            "timestamp": (
                self._origin + timedelta(seconds=self.settings.clock_step_seconds * self._count)
            ).isoformat(),
            "actor": actor,
            "action": action,
            "decision": decision,
            "reason": reason,
            "human_required": bool(human_required),
            "partner_id": partner_id,
            "doc_id": doc_id,
            "control_id": control_id,
            "input_hash": hashlib.sha256(serialised.encode("utf-8")).hexdigest(),
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
        self._count += 1
        return record


def reset_audit_log(path: str | Path) -> None:
    """Truncate the audit log so a pipeline run starts a fresh sequence."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def verify_audit_log(path: str | Path, expected_count: int | None = None) -> dict[str, Any]:
    """Verify the audit log is complete, sequential and well-formed.

    Args:
        path: JSONL log path.
        expected_count: When supplied, the log must contain exactly this many
            entries -- the check that every automated decision was recorded.

    Returns:
        A summary with the entry count and first/last timestamps.

    Raises:
        ValueError: If the log has gaps, duplicate sequence numbers, malformed
            JSON, missing keys, or the wrong entry count.
    """
    path = Path(path)
    if not path.exists():
        raise ValueError(f"audit log does not exist: {path}")

    entries: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"line {line_number} is not valid JSON: {exc}") from exc
            missing = [key for key in REQUIRED_AUDIT_KEYS if key not in record]
            if missing:
                raise ValueError(f"line {line_number} missing keys: {missing}")
            entries.append(record)

    for expected_seq, record in enumerate(entries, start=1):
        if record["seq"] != expected_seq:
            raise ValueError(f"audit sequence gap: expected {expected_seq}, found {record['seq']}")
        if len(str(record["input_hash"])) != 64:
            raise ValueError(f"line {expected_seq}: input_hash is not a sha256 digest")
        try:
            datetime.fromisoformat(str(record["timestamp"]))
        except ValueError as exc:
            raise ValueError(f"line {expected_seq}: bad timestamp {record['timestamp']}") from exc

    if expected_count is not None and len(entries) != expected_count:
        raise ValueError(f"audit log has {len(entries)} entries, expected {expected_count}")

    return {
        "entries": len(entries),
        "first_timestamp": entries[0]["timestamp"] if entries else None,
        "last_timestamp": entries[-1]["timestamp"] if entries else None,
    }


def _flag_lookup(
    flags_df: pd.DataFrame | None,
) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Split optional flags into partner-level and document-level lookups."""
    partner_level: dict[str, dict[str, Any]] = {}
    doc_level: dict[tuple[str, str], dict[str, Any]] = {}
    if flags_df is None or flags_df.empty:
        return partner_level, doc_level
    for row in flags_df.to_dict(orient="records"):
        partner_id = str(row.get("partner_id", ""))
        if row.get("doc_id") and not pd.isna(row.get("doc_id")):
            doc_level[(partner_id, str(row["doc_id"]))] = row
        else:
            partner_level[partner_id] = row
    return partner_level, doc_level


def route(
    extractions_df: pd.DataFrame,
    settings: Settings,
    partners_df: pd.DataFrame | None = None,
    flags_df: pd.DataFrame | None = None,
    audit_writer: AuditWriter | None = None,
    audit_log_path: str | Path | None = None,
) -> pd.DataFrame:
    """Assign every extraction a disposition, a reason and reviewer guidance.

    Rules (first match wins):

    1. No document body -> ``AUTO_REJECT`` (partner must resubmit).
    2. Sanctions signal -> ``NEEDS_HUMAN_REVIEW``.
    3. Duplicate-entity signal -> ``NEEDS_HUMAN_REVIEW``.
    4. Extracted legal name disagrees with the partner record -> review.
    5. A required field is empty -> review.
    6. Confidence below ``settings.confidence_threshold`` -> review.
    7. Otherwise -> ``AUTO_ACCEPT``.

    Args:
        extractions_df: Output of :func:`partnerrisk.extract.extract_all`.
        settings: Thresholds and audit-log location.
        partners_df: Optional partner records used for legal-name comparison.
        flags_df: Optional partner- or doc-level sanctions/duplicate signals.
        audit_writer: Writer to reuse; a new one is created when omitted.
        audit_log_path: Override the audit-log path.

    Returns:
        The extraction frame plus routing columns, including ``disposition``.
    """
    frame = extractions_df.copy()
    if "partner_legal_name" not in frame.columns:
        if partners_df is not None and not partners_df.empty:
            names = partners_df[["partner_id", "legal_name"]].rename(
                columns={"legal_name": "partner_legal_name"}
            )
            frame = frame.merge(names, on="partner_id", how="left")
        else:
            frame["partner_legal_name"] = ""
    frame["partner_legal_name"] = frame["partner_legal_name"].fillna("")

    partner_flags, doc_flags = _flag_lookup(flags_df)
    writer = audit_writer or AuditWriter(audit_log_path or settings.audit_log_path, settings)

    decisions: list[dict[str, Any]] = []
    for row in frame.to_dict(orient="records"):
        partner_id = str(row["partner_id"])
        doc_id = str(row["doc_id"])
        partner_name = str(row.get("partner_legal_name") or "")
        extracted_name = str(row.get("extracted_legal_name") or "")
        similarity = name_similarity(extracted_name, partner_name) if extracted_name else 0.0

        flags = partner_flags.get(partner_id, {})
        flags = {**flags, **doc_flags.get((partner_id, doc_id), {})}
        sanctions_signal = bool(flags.get("sanctions_signal", False))
        duplicate_signal = bool(flags.get("duplicate_signal", False))
        sanctions_evidence = str(flags.get("sanctions_evidence") or "")
        duplicate_evidence = str(flags.get("duplicate_evidence") or "")

        file_state = str(row.get("file_state") or "received")
        empty_fields = [
            field
            for field in required_fields(str(row.get("doc_type") or ""))
            if not row.get(field) and not (field == "signature_present" and row.get(field) is True)
        ]

        disposition = AUTO_ACCEPT
        issue = ""
        reason = "All automated checks passed"
        rule_id = "ALL_CHECKS_PASSED"
        evidence = ""
        human_required = False

        if file_state == "missing" or not str(row.get("source_excerpt") or "").strip():
            disposition = AUTO_REJECT
            issue = "DOCUMENT_NOT_PROVIDED"
            rule_id = "REQUIRED_DOCUMENT"
            reason = "No document body was submitted; submission rejected pending resubmission"
            evidence = f"file_state={file_state}; extracted fields empty"
        elif sanctions_signal:
            disposition = NEEDS_HUMAN_REVIEW
            issue = "SANCTIONS_SIGNAL"
            rule_id = "SANCTIONS_SCREEN"
            reason = "Partner name screened positive against the watchlist"
            evidence = sanctions_evidence or f"extracted name '{extracted_name}' matched watchlist"
            human_required = True
        elif duplicate_signal:
            disposition = NEEDS_HUMAN_REVIEW
            issue = "DUPLICATE_SIGNAL"
            rule_id = "DUPLICATE_SCREEN"
            reason = "Partner record matched another entity"
            evidence = duplicate_evidence or f"partner '{partner_name}' has a duplicate record"
            human_required = True
        elif extracted_name and partner_name and similarity < settings.name_match_threshold:
            disposition = NEEDS_HUMAN_REVIEW
            issue = "NAME_MISMATCH"
            rule_id = "NAME_MATCH"
            reason = "Extracted legal name disagrees with the partner record"
            evidence = (
                f"extracted='{extracted_name}' vs partner='{partner_name}' "
                f"(similarity {similarity:.2f} < {settings.name_match_threshold:.2f})"
            )
            human_required = True
        elif empty_fields:
            disposition = NEEDS_HUMAN_REVIEW
            issue = "MISSING_FIELD"
            rule_id = "REQUIRED_FIELD"
            reason = f"Required fields empty: {', '.join(empty_fields)}"
            evidence = f"missing fields: {', '.join(empty_fields)}; notes: {row.get('notes', '')}"
            human_required = True
        elif float(row.get("confidence", 0.0)) < settings.confidence_threshold:
            disposition = NEEDS_HUMAN_REVIEW
            issue = "LOW_CONFIDENCE"
            rule_id = "CONFIDENCE_THRESHOLD"
            reason = (
                f"Confidence {float(row.get('confidence', 0.0)):.2f} is below "
                f"{settings.confidence_threshold:.2f}"
            )
            evidence = f"confidence {float(row.get('confidence', 0.0)):.2f}; {row.get('notes', '')}"
            human_required = True

        actor = (
            f"rule:{rule_id}"
            if rule_id != "ALL_CHECKS_PASSED"
            else f"automation:{row.get('extractor_name', 'stub')}"
        )
        writer.append(
            actor=actor,
            action="extraction_route",
            decision=disposition,
            reason=f"{issue + ': ' if issue else ''}{reason}",
            human_required=human_required,
            payload={
                "partner_id": partner_id,
                "doc_id": doc_id,
                "doc_type": row.get("doc_type"),
                "extracted_legal_name": extracted_name,
                "extracted_tax_id": row.get("extracted_tax_id"),
                "confidence": row.get("confidence"),
                "partner_legal_name": partner_name,
                "similarity": similarity,
                "sanctions_signal": sanctions_signal,
                "duplicate_signal": duplicate_signal,
            },
            partner_id=partner_id,
            doc_id=doc_id,
        )

        decisions.append(
            {
                "disposition": disposition,
                "issue": issue,
                "routing_reason": f"{issue + ': ' if issue else ''}{reason}",
                "route_rule": rule_id,
                "priority": ISSUE_PRIORITY.get(issue, 99),
                "suggested_action": SUGGESTED_ACTIONS.get(issue, ""),
                "evidence": evidence,
                "human_required": human_required,
                "partner_legal_name": partner_name,
                "name_similarity": similarity,
            }
        )

    routed = pd.concat([frame.reset_index(drop=True), pd.DataFrame(decisions)], axis=1)
    counts = routed["disposition"].value_counts().to_dict()
    logger.info(
        "routed %d extractions: %s",
        len(routed),
        {key: int(value) for key, value in counts.items()},
    )
    return routed


def write_exception_queue(routed_df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Write the human-review queue ordered by business priority.

    Only ``NEEDS_HUMAN_REVIEW`` items enter the queue; auto-accepted and
    auto-rejected decisions stay in the audit log and extractions file.

    Args:
        routed_df: Output of :func:`route`.
        settings: Supplies the output path.

    Returns:
        The queue frame that was written (possibly empty).
    """
    queue = routed_df[routed_df["disposition"] == NEEDS_HUMAN_REVIEW].copy()
    queue = queue.sort_values(
        by=["priority", "confidence", "partner_id", "doc_id"], ascending=[True, True, True, True]
    )
    columns = [
        "partner_id",
        "doc_id",
        "issue",
        "evidence",
        "confidence",
        "suggested_action",
        "reviewer_decision",
        "reviewer_notes",
        "priority",
        "doc_type",
        "partner_legal_name",
    ]
    if queue.empty:
        queue = pd.DataFrame(columns=columns)
    else:
        queue["reviewer_decision"] = ""
        queue["reviewer_notes"] = ""
        queue = queue[columns]

    settings.out_dir.mkdir(parents=True, exist_ok=True)
    queue.to_csv(settings.exception_queue_path, index=False)
    logger.info("wrote %d queue items to %s", len(queue), settings.exception_queue_path)
    return queue


def record_review_decision(
    settings: Settings,
    partner_id: str,
    doc_id: str,
    issue: str,
    decision: str,
    notes: str = "",
) -> dict[str, Any]:
    """Record a human reviewer's decision in the audit log and queue file.

    Args:
        settings: Supplies paths.
        partner_id: Partner under review.
        doc_id: Document under review.
        issue: Queue issue code.
        decision: ``ACCEPT``, ``REJECT`` or ``ESCALATE``.
        notes: Reviewer rationale.

    Returns:
        The audit record appended.

    Raises:
        ValueError: If the decision is not one of the allowed values.
    """
    allowed = {"ACCEPT", "REJECT", "ESCALATE"}
    if decision not in allowed:
        raise ValueError(f"decision must be one of {sorted(allowed)}")

    writer = AuditWriter(settings.audit_log_path, settings)
    record = writer.append(
        actor="human:reviewer",
        action="human_review",
        decision=decision,
        reason=f"{issue}: {notes}".strip(": "),
        human_required=False,
        payload={"partner_id": partner_id, "doc_id": doc_id, "issue": issue, "notes": notes},
        partner_id=partner_id,
        doc_id=doc_id,
    )

    queue_path = settings.exception_queue_path
    if queue_path.exists():
        queue = pd.read_csv(queue_path)
        mask = (queue["partner_id"].astype(str) == str(partner_id)) & (
            queue["doc_id"].astype(str) == str(doc_id)
        )
        if mask.any():
            queue["reviewer_decision"] = queue["reviewer_decision"].astype("object")
            queue["reviewer_notes"] = queue["reviewer_notes"].astype("object")
            queue.loc[mask, "reviewer_decision"] = decision
            queue.loc[mask, "reviewer_notes"] = notes
            queue.to_csv(queue_path, index=False)
    return record
