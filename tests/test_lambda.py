"""Tests for the serverless control-check handler."""

from __future__ import annotations

import pytest

from partnerrisk.config import get_settings
from partnerrisk.controls import CONTROL_REGISTRY, run_all_controls
from partnerrisk.datagen import generate_dataset, write_csv_copies
from partnerrisk.db import build_db, connect
from partnerrisk.extract import StubExtractor, extract_all
from partnerrisk.lambda_handler import lambda_handler


@pytest.fixture()
def lambda_env(tmp_path, monkeypatch):
    """Build an isolated warehouse, extractions file and environment for the handler."""
    settings = get_settings(n_partners=40, out_dir=tmp_path)
    frames = generate_dataset(settings)
    write_csv_copies(frames, settings)
    build_db(frames, settings)
    extractions = extract_all(frames["onboarding_docs"], StubExtractor())
    extractions.to_csv(settings.extractions_path, index=False)

    monkeypatch.setenv("PARTNERRISK_OUT_DIR", str(tmp_path))
    monkeypatch.setenv("PARTNERRISK_DB_PATH", str(settings.db_path))
    return settings, extractions


def test_lambda_returns_200_and_matches_direct_run(lambda_env) -> None:
    """The handler's total findings equal a direct run_all_controls call."""
    settings, extractions = lambda_env
    response = lambda_handler({"control_ids": list(CONTROL_REGISTRY)}, None)
    assert response["statusCode"] == 200
    assert response["findings"] > 0

    conn = connect(settings)
    try:
        direct = run_all_controls(conn, extractions, settings)
    finally:
        conn.close()
    assert response["findings"] == len(direct)
    assert sum(response["by_control"].values()) == response["findings"]
    assert response["duration_ms"] >= 0


def test_lambda_control_subset_and_partner_filter(lambda_env) -> None:
    """Control and partner filters are honoured in the response."""
    settings, extractions = lambda_env
    target = str(extractions.loc[extractions["doc_type"] == "W9", "partner_id"].iloc[0])
    response = lambda_handler({"control_ids": ["CTRL_DOC_MISSING"], "partner_ids": [target]}, None)
    assert response["statusCode"] == 200
    assert set(response["by_control"]) == {"CTRL_DOC_MISSING"}
    assert response["partners_scanned"] == 1
    assert response["findings"] <= 5  # at most one missing row per required doc type


def test_lambda_missing_warehouse_returns_500(tmp_path, monkeypatch) -> None:
    """A missing warehouse is a clean 500, not an unhandled exception."""
    monkeypatch.setenv("PARTNERRISK_OUT_DIR", str(tmp_path))
    monkeypatch.setenv("PARTNERRISK_DB_PATH", str(tmp_path / "absent.db"))
    response = lambda_handler({}, None)
    assert response["statusCode"] == 500
    assert "warehouse not found" in response["error"]
    assert response["findings"] == 0


def test_lambda_unknown_control_returns_500(lambda_env) -> None:
    """An invalid control id is reported through the handler contract."""
    response = lambda_handler({"control_ids": ["CTRL_NOPE"]}, None)
    assert response["statusCode"] == 500
    assert "unknown control ids" in response["error"]
