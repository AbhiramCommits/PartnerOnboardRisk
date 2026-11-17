"""Tests for the synthetic lifecycle generator and warehouse load."""

from __future__ import annotations

import pandas as pd
import pytest

from partnerrisk.config import FAILURE_TYPES, get_settings
from partnerrisk.datagen import generate_dataset, write_csv_copies
from partnerrisk.db import build_db, connect, query, table_counts


@pytest.fixture(scope="module")
def settings(tmp_path_factory: pytest.TempPathFactory):
    """Isolated settings with a smaller population for fast tests."""
    out = tmp_path_factory.mktemp("datagen")
    return get_settings(n_partners=100, out_dir=out)


@pytest.fixture(scope="module")
def frames(settings):
    """Generated frames shared by the module's tests."""
    return generate_dataset(settings)


def test_determinism_same_seed(settings) -> None:
    """Two runs with the same seed produce an identical partner table."""
    first = generate_dataset(settings)["partners"]
    second = generate_dataset(settings)["partners"]
    left = pd.util.hash_pandas_object(first, index=False).sum()
    right = pd.util.hash_pandas_object(second, index=False).sum()
    assert left == right
    assert first.equals(second)


def test_row_counts_match_settings(settings, frames) -> None:
    """Core tables have the expected cardinality for the configured population."""
    assert len(frames["partners"]) == settings.n_partners
    assert len(frames["onboarding_docs"]) == settings.n_partners * 5
    assert len(frames["orders"]) >= settings.n_partners * 2
    assert len(frames["invoices"]) == len(frames["orders"])
    assert len(frames["access_grants"]) > 0


def test_every_failure_type_seeded_at_least_five(frames) -> None:
    """Ground truth must cover every control with enough cases to measure recall."""
    counts = frames["seeded_failures"]["failure_type"].value_counts()
    for failure_type in FAILURE_TYPES:
        assert counts.get(failure_type, 0) >= 5, failure_type


def test_referential_integrity(frames) -> None:
    """Every child row points at a real parent row."""
    partner_ids = set(frames["partners"]["partner_id"])
    order_ids = set(frames["orders"]["order_id"])
    assert set(frames["orders"]["partner_id"]) <= partner_ids
    assert set(frames["invoices"]["partner_id"]) <= partner_ids
    assert set(frames["invoices"]["order_id"]) <= order_ids
    assert set(frames["access_grants"]["partner_id"]) <= partner_ids
    assert set(frames["onboarding_docs"]["partner_id"]) <= partner_ids
    assert set(frames["seeded_failures"]["partner_id"]) <= partner_ids


def test_duplicate_pairs_share_tax_id(frames) -> None:
    """The duplicate-entity seeding actually creates shared tax identifiers."""
    duplicates = frames["seeded_failures"][
        frames["seeded_failures"]["failure_type"] == "DUPLICATE_ENTITY"
    ]
    assert len(duplicates) >= 10
    duplicated_partners = set(duplicates["partner_id"])
    tax_ids = frames["partners"].set_index("partner_id").loc[sorted(duplicated_partners), "tax_id"]
    assert tax_ids.duplicated().any()


def test_missing_docs_are_marked_missing(frames) -> None:
    """MISSING_DOC ground truth aligns with file_state='missing' rows."""
    docs = frames["onboarding_docs"]
    missing = docs[docs["file_state"] == "missing"]
    truth_partners = set(
        frames["seeded_failures"].loc[
            frames["seeded_failures"]["failure_type"] == "MISSING_DOC", "partner_id"
        ]
    )
    assert len(missing) > 0
    assert set(missing["partner_id"]) <= truth_partners


def test_db_roundtrip(settings, frames) -> None:
    """The warehouse loads frames and answers SQL with the same row counts."""
    write_csv_copies(frames, settings)
    build_db(frames, settings)
    conn = connect(settings)
    try:
        counts = table_counts(conn)
        assert counts["partners"] == len(frames["partners"])
        assert counts["invoices"] == len(frames["invoices"])
        result = query("SELECT COUNT(*) AS n FROM partners", conn)
        assert int(result.loc[0, "n"]) == settings.n_partners
    finally:
        conn.close()
