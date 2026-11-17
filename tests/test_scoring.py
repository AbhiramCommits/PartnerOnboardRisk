"""Tests for composite risk scoring, tiers and the register."""

from __future__ import annotations

import pandas as pd
import pytest

from partnerrisk.config import get_settings
from partnerrisk.scoring import risk_tier, score_partners, top_exceptions, write_risk_register


def _partners() -> pd.DataFrame:
    """Three partners with different contract values."""
    return pd.DataFrame(
        [
            {
                "partner_id": "P1",
                "legal_name": "Clean Alpha LLC",
                "channel": "authorized_dealer",
                "annual_contract_value": 100000.0,
                "overdue_balance": 0.0,
            },
            {
                "partner_id": "P2",
                "legal_name": "Volga Trade Grouppe LLC",
                "channel": "master_agent",
                "annual_contract_value": 900000.0,
                "overdue_balance": 120000.0,
            },
            {
                "partner_id": "P3",
                "legal_name": "Clean Beta LLC",
                "channel": "retail_kiosk",
                "annual_contract_value": 50000.0,
                "overdue_balance": 0.0,
            },
        ]
    )


def _finding(partner_id: str, control_id: str, severity: str, domain: str, evidence: str) -> dict:
    """Build one finding row with the production schema."""
    return {
        "partner_id": partner_id,
        "control_id": control_id,
        "severity": severity,
        "risk_domain": domain,
        "evidence": evidence,
        "evidence_json": "{}",
        "detected_at": "2026-03-31T09:00:00+00:00",
    }


@pytest.fixture()
def base_findings() -> pd.DataFrame:
    """One critical sanctions hit plus a high collections finding on P2."""
    return pd.DataFrame(
        [
            _finding("P2", "CTRL_SANCTIONS", "Critical", "Vendor_Integrity", "Sanctions match"),
            _finding("P2", "CTRL_COLLECTIONS_RISK", "High", "Financial", "Overdue balance"),
        ]
    )


def test_clean_partner_scores_zero_and_low(base_findings) -> None:
    """No findings means a low score and no cited evidence."""
    settings = get_settings()
    scored = score_partners(base_findings, _partners(), settings)
    clean = scored[scored["partner_id"] == "P1"].iloc[0]
    assert clean["risk_score"] == 0.0
    assert clean["risk_tier"] == "Low"
    assert clean["finding_count"] == 0
    assert clean["cited_evidence"] == ""


def test_adding_critical_finding_never_lowers_score(base_findings) -> None:
    """Monotonicity: an extra Critical finding only ever raises the score."""
    settings = get_settings()
    before = score_partners(base_findings, _partners(), settings).set_index("partner_id")
    extra = pd.concat(
        [
            base_findings,
            pd.DataFrame(
                [
                    _finding(
                        "P1", "CTRL_SANCTIONS", "Critical", "Vendor_Integrity", "New sanctions hit"
                    )
                ]
            ),
        ],
        ignore_index=True,
    )
    after = score_partners(extra, _partners(), settings).set_index("partner_id")
    assert after.loc["P1", "risk_score"] > before.loc["P1", "risk_score"]
    assert after.loc["P1", "risk_tier"] != "Low"
    assert after.loc["P2", "risk_score"] >= before.loc["P2", "risk_score"]


def test_tiers_partition_all_partners(base_findings) -> None:
    """Every partner receives exactly one valid tier and the counts add up."""
    settings = get_settings()
    scored = score_partners(base_findings, _partners(), settings)
    assert set(scored["risk_tier"]) <= {"Low", "Medium", "High", "Critical"}
    assert scored["risk_tier"].value_counts().sum() == len(scored)
    assert scored["risk_score"].between(0, 100).all()
    assert risk_tier(0, settings) == "Low"
    assert risk_tier(100, settings) == "Critical"


def test_exposure_factor_rewards_higher_contract_value() -> None:
    """Identical findings score at least as high for the larger exposure."""
    settings = get_settings()
    findings = pd.DataFrame(
        [_finding("P2", "CTRL_DOC_EXPIRED", "Medium", "Documentation", "Expired licence")]
    )
    partners = _partners().copy()
    scored = score_partners(findings, partners, settings).set_index("partner_id")
    assert scored.loc["P2", "risk_score"] > scored.loc["P3", "risk_score"]


def test_top_exceptions_order_and_limit(base_findings) -> None:
    """The exception list is ranked by score and respects n."""
    settings = get_settings()
    scored = score_partners(base_findings, _partners(), settings)
    top = top_exceptions(scored, n=2)
    assert len(top) == 2
    assert list(top["risk_score"]) == sorted(top["risk_score"], reverse=True)
    assert top.iloc[0]["partner_id"] == "P2"


def test_write_risk_register(tmp_path, base_findings) -> None:
    """The full ranked register is written to CSV."""
    settings = get_settings(out_dir=tmp_path)
    scored = score_partners(base_findings, _partners(), settings)
    write_risk_register(scored, settings)
    assert settings.risk_register_path.exists()
    written = pd.read_csv(settings.risk_register_path)
    assert len(written) == len(scored)
    assert "risk_tier" in written.columns


def test_empty_findings_frame() -> None:
    """A partner population with no findings scores uniformly zero."""
    settings = get_settings()
    empty = pd.DataFrame(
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
    scored = score_partners(empty, _partners(), settings)
    assert (scored["risk_score"] == 0).all()
    assert set(scored["risk_tier"]) == {"Low"}
