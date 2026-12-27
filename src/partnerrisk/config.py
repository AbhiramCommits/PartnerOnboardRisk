"""Central configuration for the PartnerOnboardRisk simulation.

All tunable assumptions live here so a reviewer can trace every number in the
impact report back to a single, documented constant. Two kinds of values appear
below:

* **Simulation parameters** (seeded failure rates, population size) control the
  synthetic data. They are not measurements of any real company.
* **Stated assumptions** (reviewer minutes per artifact, human catch rates)
  model a manual review process. They are labelled ``ASSUMPTION`` and are
  deliberately conservative, but they are *not* measured facts.

Every random process uses ``seed`` (42 by default) so two runs on the same
machine produce byte-identical partner data and identical reported metrics.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]

REQUIRED_DOC_TYPES: tuple[str, ...] = (
    "W9",
    "BUSINESS_LICENSE",
    "INSURANCE_COI",
    "SIGNED_DEALER_AGREEMENT",
    "BANK_LETTER",
)

DOC_TYPES_WITH_EXPIRY: tuple[str, ...] = (
    "BUSINESS_LICENSE",
    "INSURANCE_COI",
    "SIGNED_DEALER_AGREEMENT",
)

CHANNELS: tuple[str, ...] = ("authorized_dealer", "master_agent", "retail_kiosk")

REGIONS: tuple[str, ...] = ("Northeast", "Southeast", "Midwest", "Southwest", "West")

RISK_DOMAINS: tuple[str, ...] = ("Access", "Vendor_Integrity", "Financial", "Documentation")

SEVERITY_WEIGHTS: dict[str, float] = {
    "Critical": 10.0,
    "High": 6.0,
    "Medium": 3.0,
    "Low": 1.0,
}

# Domain multipliers used by the composite score. Vendor-integrity and financial
# issues carry more weight because they can trigger regulatory or credit loss.
DOMAIN_WEIGHTS: dict[str, float] = {
    "Vendor_Integrity": 1.30,
    "Financial": 1.15,
    "Access": 1.10,
    "Documentation": 1.00,
}

# Absolute score bands. Composite scores are not relative to the population, so
# adding a finding can never lower an existing partner's score.
TIER_THRESHOLDS: dict[str, float] = {
    "Critical": 70.0,
    "High": 45.0,
    "Medium": 20.0,
}

CONTROL_TO_FAILURE: dict[str, str] = {
    "CTRL_DOC_MISSING": "MISSING_DOC",
    "CTRL_DOC_EXPIRED": "EXPIRED_DOC",
    "CTRL_NAME_MISMATCH": "NAME_MISMATCH",
    "CTRL_DUPLICATE_ENTITY": "DUPLICATE_ENTITY",
    "CTRL_SANCTIONS": "SANCTIONS_HIT",
    "CTRL_SOD_CONFLICT": "SOD_CONFLICT",
    "CTRL_DORMANT_ACCESS": "DORMANT_ACCESS",
    "CTRL_COLLECTIONS_RISK": "COLLECTIONS_RISK",
}

FAILURE_TYPES: tuple[str, ...] = tuple(CONTROL_TO_FAILURE.values())


@dataclass(frozen=True)
class Settings:
    """Immutable run configuration.

    Args:
        seed: Seed for ``numpy`` and ``random``; every generator uses it.
        n_partners: Size of the synthetic partner population.
        analysis_date: Fixed "as of" date for aging and dormancy calculations.
        out_dir: Directory for every generated artifact.
        db_path: SQLite warehouse file.
        data_dir: CSV copies of the warehouse tables.
        watchlist_path: Bundled synthetic watchlist used for sanctions screening.
        confidence_threshold: Extraction confidence below this routes to a human.
        name_match_threshold: SequenceMatcher ratio below this counts as a name
            mismatch (both for extraction review and duplicate-entity screening).
        sanctions_threshold: SequenceMatcher ratio at or above this is a
            sanctions hit. Documented for boundary tests.
    """

    seed: int = 42
    n_partners: int = 240
    analysis_date: str = "2026-03-31"
    out_dir: Path = PROJECT_ROOT / "out"
    data_dir: Path = PROJECT_ROOT / "out" / "data"
    db_path: Path = PROJECT_ROOT / "out" / "partnerrisk.db"
    schema_path: Path = PROJECT_ROOT / "sql" / "schema.sql"
    sql_dir: Path = PROJECT_ROOT / "sql"
    watchlist_path: Path = PROJECT_ROOT / "data" / "watchlist.csv"

    # ------------------------------------------------------------------
    # Seeded control-failure rates (fraction of partners, unless noted).
    # These create the ground truth used for recall/precision measurement.
    # ------------------------------------------------------------------
    missing_doc_rate: float = 0.12  # fraction of partner-document rows
    expired_doc_rate: float = 0.09  # fraction of expiry-bearing documents
    name_mismatch_rate: float = 0.10
    duplicate_pair_count: int = 16  # disjoint pairs of duplicated partners
    sanctions_rate: float = 0.06
    sod_rate: float = 0.12
    dormant_rate: float = 0.12
    collections_rate: float = 0.10
    illegible_doc_rate: float = 0.03

    # ------------------------------------------------------------------
    # Extraction + human-review routing.
    # ------------------------------------------------------------------
    confidence_threshold: float = 0.80
    name_match_threshold: float = 0.90
    sanctions_threshold: float = 0.85

    # ------------------------------------------------------------------
    # Baseline (current-state manual process) — STATED ASSUMPTIONS, not
    # measured facts. Change them here and every impact figure recomputes.
    # ------------------------------------------------------------------
    manual_sample_rate: float = 0.20
    manual_minutes_per_document: float = 8.0
    manual_minutes_per_access_grant: float = 5.0
    manual_minutes_per_duplicate_check: float = 10.0
    manual_minutes_per_sod_check: float = 6.0
    manual_productive_hours_per_day: float = 6.0
    manual_false_positive_rate: float = 0.15  # share of sampled partners raising a false query

    # Per-check human detection rates: a reviewer catches this share of seeded
    # failures *inside* the sample. Also stated assumptions.
    manual_catch_rates: dict[str, float] = field(
        default_factory=lambda: {
            "MISSING_DOC": 0.85,
            "EXPIRED_DOC": 0.80,
            "NAME_MISMATCH": 0.70,
            "DUPLICATE_ENTITY": 0.60,
            "SANCTIONS_HIT": 0.90,
            "SOD_CONFLICT": 0.65,
            "DORMANT_ACCESS": 0.70,
            "COLLECTIONS_RISK": 0.75,
        }
    )

    # ------------------------------------------------------------------
    # Automated run — stated assumptions.
    # ------------------------------------------------------------------
    exception_minutes: float = 7.0  # reviewer minutes per human-review queue item
    automation_runtime_minutes: float = 2.0  # full-population batch runtime
    business_hours_per_day: float = 8.0

    # ------------------------------------------------------------------
    # Audit log clock. Deterministic so tests and repeat runs match exactly.
    # ------------------------------------------------------------------
    clock_start: str = "2026-04-01T09:00:00+00:00"
    clock_step_seconds: int = 1

    # ------------------------------------------------------------------
    # Presentation
    # ------------------------------------------------------------------
    top_exceptions_n: int = 25

    # ------------------------------------------------------------------
    # Optional LLM extraction. Only used with ``--extractor llm`` and a key.
    # ------------------------------------------------------------------
    llm_model: str = "gpt-4o-mini"  # OPENAI_MODEL in the environment wins
    llm_max_retries: int = 2

    @property
    def exception_queue_path(self) -> Path:
        """CSV path for the human-review queue."""
        return self.out_dir / "exception_queue.csv"

    @property
    def audit_log_path(self) -> Path:
        """Append-only JSONL audit log path."""
        return self.out_dir / "audit_log.jsonl"

    @property
    def findings_path(self) -> Path:
        """CSV path for control findings."""
        return self.out_dir / "findings.csv"

    @property
    def risk_register_path(self) -> Path:
        """CSV path for the scored risk register."""
        return self.out_dir / "risk_register.csv"

    @property
    def impact_json_path(self) -> Path:
        """JSON path for impact metrics."""
        return self.out_dir / "impact_metrics.json"

    @property
    def extractions_path(self) -> Path:
        """CSV path for raw extraction results."""
        return self.out_dir / "extractions.csv"


def get_settings(**overrides: Any) -> Settings:
    """Return a :class:`Settings` instance with optional field overrides.

    ``out_dir`` and ``data_dir`` are kept consistent when only ``out_dir`` is
    supplied, and ``db_path`` follows the output directory unless explicitly
    overridden. This makes isolated test runs easy::

        get_settings(n_partners=60, out_dir=Path(tmp))

    Args:
        **overrides: Any :class:`Settings` field name and replacement value.

    Returns:
        A frozen settings object.

    Raises:
        TypeError: If an unknown field name is supplied.
    """
    valid = {f.name for f in dataclasses.fields(Settings)}
    unknown = set(overrides) - valid
    if unknown:
        raise TypeError(f"unknown settings fields: {sorted(unknown)}")

    if "out_dir" in overrides:
        out_dir = Path(overrides["out_dir"])
        overrides["out_dir"] = out_dir
        overrides.setdefault("data_dir", out_dir / "data")
        overrides.setdefault("db_path", out_dir / "partnerrisk.db")

    return Settings(**overrides)
