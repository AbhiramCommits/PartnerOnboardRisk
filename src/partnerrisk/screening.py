"""Partner-level screening signals reused by review routing and controls.

Sanctions screening and duplicate-entity detection are inherently fuzzy, so they
live in Python rather than SQL. This module is the single implementation; the
control layer wraps it, and the extraction reviewer consumes the same signals.
"""

from __future__ import annotations

import logging
from itertools import combinations
from pathlib import Path

import pandas as pd

from .config import Settings
from .textutil import load_watchlist, name_similarity, normalize_name

logger = logging.getLogger(__name__)


def sanctions_screen(
    partners_df: pd.DataFrame,
    watchlist_path: str | Path,
    threshold: float = 0.85,
) -> pd.DataFrame:
    """Match partner legal and DBA names against the synthetic watchlist.

    Uses ``difflib.SequenceMatcher`` over normalised names. A pair at or above
    ``threshold`` is a hit; the boundary is inclusive so a score exactly equal to
    the threshold is flagged.

    Args:
        partners_df: Partner records.
        watchlist_path: Bundled watchlist CSV.
        threshold: Similarity threshold in ``[0, 1]``.

    Returns:
        One row per hit with partner id, matched watchlist name, which field
        matched, and the similarity score.
    """
    watchlist = load_watchlist(watchlist_path)
    if not watchlist or partners_df.empty:
        return pd.DataFrame(
            columns=["partner_id", "matched_entity", "matched_field", "score", "partner_name"]
        )

    hits: list[dict[str, object]] = []
    for row in partners_df[["partner_id", "legal_name", "dba_name"]].to_dict(orient="records"):
        best: dict[str, object] | None = None
        for field in ("legal_name", "dba_name"):
            candidate = str(row.get(field) or "")
            if not candidate:
                continue
            for entry in watchlist:
                score = name_similarity(candidate, entry["name"])
                if score >= threshold and (best is None or score > float(best["score"])):
                    best = {
                        "partner_id": str(row["partner_id"]),
                        "matched_entity": entry["name"],
                        "matched_field": field,
                        "score": score,
                        "partner_name": candidate,
                    }
        if best is not None:
            hits.append(best)
    return pd.DataFrame(hits)


def duplicate_entity_pairs(partners_df: pd.DataFrame) -> pd.DataFrame:
    """Find partner pairs that share a tax id or a normalised legal name.

    Args:
        partners_df: Partner records.

    Returns:
        One row per duplicate pair with both partner ids and the reason.
    """
    rows: list[dict[str, str]] = []
    if partners_df.empty:
        return pd.DataFrame(columns=["partner_id", "duplicate_of", "reason"])
    records = partners_df[["partner_id", "legal_name", "tax_id"]].to_dict(orient="records")
    normalised = {str(r["partner_id"]): normalize_name(str(r["legal_name"])) for r in records}
    for left, right in combinations(records, 2):
        left_id, right_id = str(left["partner_id"]), str(right["partner_id"])
        reasons: list[str] = []
        if str(left["tax_id"]) == str(right["tax_id"]):
            reasons.append(f"shared tax_id {left['tax_id']}")
        if normalised[left_id] and normalised[left_id] == normalised[right_id]:
            reasons.append("normalised legal name identical")
        if reasons:
            detail = " and ".join(reasons)
            rows.append({"partner_id": left_id, "duplicate_of": right_id, "reason": detail})
            rows.append({"partner_id": right_id, "duplicate_of": left_id, "reason": detail})
    return pd.DataFrame(rows, columns=["partner_id", "duplicate_of", "reason"])


def partner_signal_flags(
    partners_df: pd.DataFrame,
    docs_df: pd.DataFrame,
    settings: Settings,
) -> pd.DataFrame:
    """Attach sanctions and duplicate signals to each partner's identity document.

    Screening once per partner avoids flagging every one of the five documents.
    The W9 is the identity document; when it is unavailable the first document is
    used instead.

    Args:
        partners_df: Partner records.
        docs_df: Onboarding documents.
        settings: Thresholds and watchlist path.

    Returns:
        Document-level flags with evidence strings ready for the queue.
    """
    sanctions = sanctions_screen(partners_df, settings.watchlist_path, settings.sanctions_threshold)
    duplicates = duplicate_entity_pairs(partners_df)

    sanctions_by_partner = {
        str(row["partner_id"]): row for row in sanctions.to_dict(orient="records")
    }
    duplicate_by_partner: dict[str, list[dict[str, object]]] = {}
    for row in duplicates.to_dict(orient="records"):
        duplicate_by_partner.setdefault(str(row["partner_id"]), []).append(row)

    identity_docs = (
        docs_df.sort_values(["partner_id", "doc_type"])
        .assign(is_w9=docs_df["doc_type"].eq("W9").astype(int))
        .sort_values(["partner_id", "is_w9", "doc_id"], ascending=[True, False, True])
        .drop_duplicates("partner_id", keep="first")
    )
    doc_by_partner = {
        str(row["partner_id"]): str(row["doc_id"])
        for row in identity_docs.to_dict(orient="records")
    }

    flags: list[dict[str, object]] = []
    for partner_id, doc_id in doc_by_partner.items():
        sanctions_row = sanctions_by_partner.get(partner_id)
        duplicates_rows = duplicate_by_partner.get(partner_id, [])
        flags.append(
            {
                "partner_id": partner_id,
                "doc_id": doc_id,
                "sanctions_signal": sanctions_row is not None,
                "sanctions_evidence": (
                    f"{sanctions_row['matched_field']} '{sanctions_row['partner_name']}' "
                    f"matches watchlist '{sanctions_row['matched_entity']}' "
                    f"(score {float(sanctions_row['score']):.2f})"
                    if sanctions_row is not None
                    else ""
                ),
                "duplicate_signal": bool(duplicates_rows),
                "duplicate_evidence": (
                    "Duplicate of partner(s) "
                    + ", ".join(str(r["duplicate_of"]) for r in duplicates_rows)
                    + f" ({duplicates_rows[0]['reason']})"
                    if duplicates_rows
                    else ""
                ),
            }
        )
    return pd.DataFrame(flags)
