"""Composite partner risk scoring and register generation.

The score is deliberately absolute rather than relative to the population:
adding a Critical finding can only increase a partner's score. The formula is:

1. For each risk domain, sum the severity weights of its findings.
2. Convert to a 0-100 domain score (``min(100, points * 10)``).
3. Blend domains with the configured domain multipliers.
4. Apply a severity floor so a lone Critical finding cannot be diluted to Low.
5. Multiply by an exposure factor of 0.80-1.30 driven by annual contract value
   and overdue receivable balance.
6. Cap at 100 and assign a tier.

One Critical finding is 10 points, which saturates its domain. The floor is the
business rule that a single sanctions hit is never treated as low risk, however
small the partner's contract value. Every step is monotone: adding a finding can
only raise a score.
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

from .config import DOMAIN_WEIGHTS, RISK_DOMAINS, SEVERITY_WEIGHTS, TIER_THRESHOLDS, Settings

logger = logging.getLogger(__name__)

_DOMAIN_POINT_MULTIPLIER = 10.0

# Minimum composite before the exposure multiplier, by worst finding severity.
_SEVERITY_FLOORS: dict[str, float] = {
    "Critical": 70.0,
    "High": 45.0,
    "Medium": 20.0,
    "Low": 0.0,
}
_MIN_EXPOSURE = 0.80
_EXPOSURE_RANGE = 0.50  # 0.25 for contract value + 0.25 for overdue balance


def risk_tier(score: float, settings: Settings) -> str:
    """Map a numeric composite score to Low/Medium/High/Critical.

    Args:
        score: Composite score in ``[0, 100]``.
        settings: Supplies tier thresholds.

    Returns:
        The tier name.
    """
    if score >= TIER_THRESHOLDS["Critical"]:
        return "Critical"
    if score >= TIER_THRESHOLDS["High"]:
        return "High"
    if score >= TIER_THRESHOLDS["Medium"]:
        return "Medium"
    return "Low"


def _domain_scores(findings: pd.DataFrame) -> dict[str, float]:
    """Convert a partner's findings into per-domain 0-100 scores."""
    scores: dict[str, float] = {}
    for domain in RISK_DOMAINS:
        subset = findings[findings["risk_domain"] == domain]
        points = sum(SEVERITY_WEIGHTS.get(str(sev), 0.0) for sev in subset["severity"])
        scores[domain] = min(100.0, points * _DOMAIN_POINT_MULTIPLIER)
    return scores


def _exposure_factor(acv: float, overdue: float, max_acv: float, max_overdue: float) -> float:
    """Return the 0.80-1.30 exposure multiplier for a partner."""
    acv_ratio = min(acv / max_acv, 1.0) if max_acv > 0 else 0.0
    overdue_ratio = min(overdue / max_overdue, 1.0) if max_overdue > 0 else 0.0
    return _MIN_EXPOSURE + _EXPOSURE_RANGE * (0.5 * acv_ratio + 0.5 * overdue_ratio)


def attach_overdue_exposure(
    partners_df: pd.DataFrame,
    invoices_df: pd.DataFrame,
) -> pd.DataFrame:
    """Add each partner's unpaid balance older than 60 days as an exposure column.

    Args:
        partners_df: Partner master data.
        invoices_df: Invoice ledger.

    Returns:
        A copy of ``partners_df`` with ``overdue_balance`` populated.
    """
    out = partners_df.copy()
    if invoices_df.empty:
        out["overdue_balance"] = 0.0
        return out
    paid_missing = invoices_df["paid_date"].isna()
    overdue = invoices_df[paid_missing & (invoices_df["days_past_due"] > 60)]
    balances = overdue.groupby("partner_id")["amount"].sum()
    out["overdue_balance"] = out["partner_id"].map(balances).fillna(0.0).astype(float)
    return out


def score_partners(
    findings_df: pd.DataFrame,
    partners_df: pd.DataFrame,
    settings: Settings,
) -> pd.DataFrame:
    """Score every partner and explain the score with evidence.

    Args:
        findings_df: Output of :func:`partnerrisk.controls.run_all_controls`.
        partners_df: Partner master data. If it carries an ``overdue_balance``
            column (added by the pipeline from unpaid invoices), that value feeds
            the exposure factor; otherwise overdue exposure is zero.
        settings: Tier thresholds.

    Returns:
        One row per partner with ``risk_score``, ``risk_tier``,
        ``top_control_ids``, ``finding_count`` and ``cited_evidence``.
    """
    partners = partners_df.copy()
    if "overdue_balance" not in partners.columns:
        partners["overdue_balance"] = 0.0
    partners["overdue_balance"] = pd.to_numeric(
        partners["overdue_balance"], errors="coerce"
    ).fillna(0.0)
    partners["annual_contract_value"] = pd.to_numeric(
        partners["annual_contract_value"], errors="coerce"
    ).fillna(0.0)

    max_acv = float(partners["annual_contract_value"].max() or 0.0)
    max_overdue = float(partners["overdue_balance"].max() or 0.0)
    domain_total_weight = sum(DOMAIN_WEIGHTS.values())

    findings = findings_df.copy()
    if findings.empty:
        findings = pd.DataFrame(
            columns=[
                "partner_id",
                "control_id",
                "severity",
                "risk_domain",
                "evidence",
                "evidence_json",
                "detected_at",
            ]
        )

    rows: list[dict[str, Any]] = []
    for partner in partners.to_dict(orient="records"):
        partner_id = str(partner["partner_id"])
        own = findings[findings["partner_id"] == partner_id]
        domains = _domain_scores(own)
        blended = sum(DOMAIN_WEIGHTS[d] * domains[d] for d in RISK_DOMAINS) / domain_total_weight
        worst_severity = max(
            (str(sev) for sev in own["severity"]),
            key=lambda sev: SEVERITY_WEIGHTS.get(sev, 0.0),
            default="Low",
        )
        base = max(blended, _SEVERITY_FLOORS.get(worst_severity, 0.0))
        exposure = _exposure_factor(
            float(partner["annual_contract_value"]),
            float(partner["overdue_balance"]),
            max_acv,
            max_overdue,
        )
        score = round(min(100.0, base * exposure), 2)

        ranked = own.assign(
            _weight=own["severity"].map(lambda sev: SEVERITY_WEIGHTS.get(str(sev), 0.0))
        ).sort_values(["_weight", "control_id"], ascending=[False, True])
        control_ids: list[str] = []
        for control_id in ranked["control_id"]:
            if control_id not in control_ids:
                control_ids.append(control_id)
        evidence = list(ranked["evidence"].head(3)) if not ranked.empty else []

        rows.append(
            {
                "partner_id": partner_id,
                "legal_name": partner["legal_name"],
                "channel": partner["channel"],
                "risk_score": score,
                "risk_tier": risk_tier(score, settings),
                "top_control_ids": "; ".join(control_ids[:3]),
                "finding_count": int(len(own)),
                "cited_evidence": " | ".join(evidence),
                "annual_contract_value": float(partner["annual_contract_value"]),
                "overdue_balance": float(partner["overdue_balance"]),
            }
        )

    scored = pd.DataFrame(rows)
    scored = scored.sort_values(
        ["risk_score", "finding_count", "partner_id"], ascending=[False, False, True]
    ).reset_index(drop=True)
    tier_counts = scored["risk_tier"].value_counts().to_dict()
    logger.info("scored %d partners; tiers=%s", len(scored), tier_counts)
    return scored


def top_exceptions(scored_df: pd.DataFrame, n: int = 25) -> pd.DataFrame:
    """Return the highest-risk partners for the reviewer's daily worklist.

    Args:
        scored_df: Output of :func:`score_partners`.
        n: Maximum rows to return.

    Returns:
        The ranked top-``n`` rows.
    """
    if scored_df.empty:
        return scored_df.copy()
    return scored_df.sort_values(
        ["risk_score", "finding_count", "partner_id"], ascending=[False, False, True]
    ).head(n)


def write_risk_register(scored_df: pd.DataFrame, settings: Settings) -> pd.DataFrame:
    """Write the full ranked register to ``out/risk_register.csv``.

    Args:
        scored_df: Output of :func:`score_partners`.
        settings: Supplies the output directory.

    Returns:
        The top exceptions written for the daily worklist.
    """
    settings.out_dir.mkdir(parents=True, exist_ok=True)
    register = scored_df.sort_values(
        ["risk_score", "finding_count", "partner_id"], ascending=[False, False, True]
    )
    register.to_csv(settings.risk_register_path, index=False)
    top = top_exceptions(register, settings.top_exceptions_n)
    logger.info(
        "wrote risk register (%d partners) and top %d exceptions to %s",
        len(register),
        len(top),
        settings.risk_register_path,
    )
    return top
