"""Tests for the findings pack: workbook, control matrix and executive slides."""

from __future__ import annotations

import pytest
from openpyxl import load_workbook
from pptx import Presentation

from partnerrisk.config import get_settings
from partnerrisk.controls import CONTROL_REGISTRY
from partnerrisk.findings_pack import (
    build_all,
    build_recommendations,
    control_matrix_frame,
    verify_workbook_sheets,
)
from partnerrisk.pipeline import run_pipeline


@pytest.fixture(scope="module")
def pack(tmp_path_factory: pytest.TempPathFactory):
    """Run a reduced pipeline once and build the full findings pack."""
    out = tmp_path_factory.mktemp("findings-pack")
    settings = get_settings(n_partners=60, out_dir=out)
    run_pipeline(settings, extractor_name="stub", fresh=True)
    artifacts = build_all(settings)
    return settings, artifacts


def test_every_artifact_written_and_non_empty(pack) -> None:
    """All expected findings-pack files exist and carry content."""
    settings, artifacts = pack
    paths = list(artifacts.values()) + [
        settings.out_dir / "control_matrix.md",
        settings.out_dir / "findings_pack.xlsx",
        settings.out_dir / "executive_summary.pptx",
    ]
    for path in paths:
        assert path.exists(), path
        assert path.stat().st_size > 0, path


def test_workbook_has_five_expected_sheets(pack) -> None:
    """The reviewer workbook has the five documented sheets and headers."""
    settings, _ = pack
    path = settings.out_dir / "findings_pack.xlsx"
    assert verify_workbook_sheets(path) == [
        "Executive_Summary",
        "Risk_Register",
        "Exception_Queue",
        "Control_Matrix",
        "Impact_Metrics",
    ]
    workbook = load_workbook(path, read_only=True)
    try:
        expected_headers = {
            "Executive_Summary": ["Metric", "Value"],
            "Risk_Register": ["partner_id", "legal_name", "channel", "risk_score", "risk_tier"],
            "Exception_Queue": ["partner_id", "doc_id", "issue", "evidence", "confidence"],
            "Control_Matrix": ["control_id", "title", "control_objective", "risk_domain"],
            "Impact_Metrics": ["Metric", "Value"],
        }
        for sheet_name, headers in expected_headers.items():
            sheet = workbook[sheet_name]
            row = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
            assert row[: len(headers)] == headers, sheet_name
    finally:
        workbook.close()


def test_control_matrix_row_count_matches_registry(pack) -> None:
    """The matrix has exactly one row per registered control."""
    settings, _ = pack
    frame = control_matrix_frame(settings)
    assert len(frame) == len(CONTROL_REGISTRY)
    assert set(frame["control_id"]) == set(CONTROL_REGISTRY)
    assert frame["findings_this_run"].sum() > 0

    workbook = load_workbook(settings.out_dir / "control_matrix.xlsx", read_only=True)
    try:
        sheet = workbook["Control_Matrix"]
        assert sheet.max_row - 1 == len(CONTROL_REGISTRY)
    finally:
        workbook.close()

    markdown = (settings.out_dir / "control_matrix.md").read_text(encoding="utf-8")
    assert "Control matrix" in markdown
    for control_id in CONTROL_REGISTRY:
        assert control_id in markdown


def test_slides_have_expected_count(pack) -> None:
    """The executive deck has title, headline, top-5 and recommendations slides."""
    settings, _ = pack
    presentation = Presentation(settings.out_dir / "executive_summary.pptx")
    assert len(presentation.slides) == 4
    texts = []
    for slide in presentation.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                texts.append(shape.text_frame.text)
    joined = "\n".join(texts)
    assert "PartnerOnboardRisk" in joined
    assert "Headline impact" in joined
    assert "Top 5 partner exceptions" in joined
    assert "Three recommendations" in joined


def test_recommendations_are_sourced_from_metrics(pack) -> None:
    """Each recommendation states a problem, an action and a measured impact."""
    settings, _ = pack
    import json

    metrics = json.loads(settings.impact_json_path.read_text(encoding="utf-8"))
    recommendations = build_recommendations(metrics)
    assert len(recommendations) == 3
    for item in recommendations:
        assert set(item) == {"problem", "recommendation", "expected_impact"}
        assert all(item.values())
    assert str(metrics["exceptions_caught_manual_missed"]) in recommendations[0]["problem"]
