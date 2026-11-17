"""The reviewer-facing findings pack: control matrix, workbook and exec slides.

This module turns machine output into the artifacts a compliance or finance
reviewer actually reads. It is read-only with respect to the pipeline: it loads
the CSVs and JSON written by :mod:`partnerrisk.pipeline` and never regenerates
data.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pptx import Presentation
from pptx.util import Inches, Pt

from .config import Settings
from .controls import CONTROL_REGISTRY

logger = logging.getLogger(__name__)

_HEADER_FILL = PatternFill("solid", fgColor="1F3864")
_HEADER_FONT = Font(color="FFFFFF", bold=True)
_TIER_FILLS = {
    "Critical": PatternFill("solid", fgColor="F4B6B6"),
    "High": PatternFill("solid", fgColor="F8CBAD"),
    "Medium": PatternFill("solid", fgColor="FFE699"),
    "Low": PatternFill("solid", fgColor="C6E0B4"),
}


def load_impact(settings: Settings) -> dict[str, Any]:
    """Load ``impact_metrics.json``.

    Raises:
        FileNotFoundError: If the pipeline has not been run.
    """
    if not settings.impact_json_path.exists():
        raise FileNotFoundError(
            f"{settings.impact_json_path} not found; run python scripts/run_pipeline.py --fresh"
        )
    return json.loads(settings.impact_json_path.read_text(encoding="utf-8"))


def control_matrix_frame(settings: Settings) -> pd.DataFrame:
    """Build one row per registered control with this run's finding count.

    Args:
        settings: Supplies paths.

    Returns:
        A DataFrame with the control-matrix columns in presentation order.
    """
    findings_path = settings.findings_path
    findings = pd.read_csv(findings_path) if findings_path.exists() else pd.DataFrame()
    counts = findings["control_id"].value_counts().to_dict() if not findings.empty else {}
    rows: list[dict[str, Any]] = []
    for control in CONTROL_REGISTRY.values():
        rows.append(
            {
                "control_id": control.control_id,
                "title": control.title,
                "control_objective": control.control_objective,
                "risk_domain": control.risk_domain,
                "lifecycle_stage": control.lifecycle_stage,
                "check_type": control.check_type,
                "frequency": control.frequency,
                "severity_weight": control.severity_weight,
                "data_source": control.data_source,
                "findings_this_run": int(counts.get(control.control_id, 0)),
                "owner_role": control.owner_role,
            }
        )
    return pd.DataFrame(rows)


def _markdown_table(frame: pd.DataFrame, columns: list[str]) -> str:
    """Render selected columns as a GitHub-flavoured Markdown table."""
    header = "| " + " | ".join(columns) + " |"
    separator = "|" + "|".join("---" for _ in columns) + "|"
    lines = [header, separator]
    for row in frame[columns].to_dict(orient="records"):
        values = [str(value).replace("|", "/").replace("\n", " ") for value in row.values()]
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def _style_sheet(worksheet: Any, freeze: str = "A2") -> None:
    """Apply header styling, freezing and sensible column widths."""
    worksheet.freeze_panes = freeze
    for cell in worksheet[1]:
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for column_cells in worksheet.columns:
        letter = get_column_letter(column_cells[0].column)
        longest = max((len(str(cell.value or "")) for cell in column_cells), default=8)
        worksheet.column_dimensions[letter].width = min(max(12, longest + 2), 60)


def build_control_matrix(settings: Settings) -> dict[str, Path]:
    """Write ``out/control_matrix.xlsx`` and ``out/control_matrix.md``.

    Args:
        settings: Supplies paths.

    Returns:
        Mapping with ``xlsx`` and ``markdown`` paths.
    """
    settings.out_dir.mkdir(parents=True, exist_ok=True)
    frame = control_matrix_frame(settings)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Control_Matrix"
    sheet.append(list(frame.columns))
    for row in frame.itertuples(index=False):
        sheet.append(list(row))
    _style_sheet(sheet)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    xlsx_path = settings.out_dir / "control_matrix.xlsx"
    workbook.save(xlsx_path)

    columns = [
        "control_id",
        "title",
        "risk_domain",
        "lifecycle_stage",
        "check_type",
        "frequency",
        "severity_weight",
        "data_source",
        "findings_this_run",
        "owner_role",
    ]
    markdown = "\n".join(
        [
            "# Control matrix",
            "",
            "One row per automated control, in lifecycle order. Finding counts are from "
            "the current run.",
            "",
            _markdown_table(frame, columns),
            "",
            "## Control objectives",
            "",
            *[
                f"- **{row.control_id} — {row.title}.** {row.control_objective}"
                for row in frame.itertuples()
            ],
            "",
        ]
    )
    md_path = settings.out_dir / "control_matrix.md"
    md_path.write_text(markdown, encoding="utf-8")
    logger.info("wrote control matrix to %s and %s", xlsx_path, md_path)
    return {"xlsx": xlsx_path, "markdown": md_path}


def _executive_rows(metrics: dict[str, Any]) -> list[tuple[str, Any]]:
    """Flatten headline metrics into label/value rows."""
    baseline = metrics["baseline"]
    automated = metrics["automated"]
    return [
        ("Partners processed", metrics["population"]),
        ("Seeded failure pairs", metrics["seeded_failures"]),
        ("Automated findings", automated["detected"]),
        ("Manual sample recall", f"{baseline['recall'] * 100:.1f}%"),
        ("Automated recall", f"{automated['recall'] * 100:.1f}%"),
        ("Manual sample precision", f"{baseline['precision'] * 100:.1f}%"),
        ("Automated precision", f"{automated['precision'] * 100:.1f}%"),
        (
            "Failures the sample missed",
            f"{metrics['exceptions_caught_manual_missed']} across "
            f"{len(metrics['exception_partner_ids'])} partners",
        ),
        ("Reviewer minutes saved", f"{metrics['manual_review_minutes_saved']:,.0f}"),
        ("Minutes saved %", f"{metrics['manual_review_minutes_saved_pct']:.1f}%"),
        ("Cycle-time reduction", f"{metrics['cycle_time_reduction_pct']:.1f}%"),
        ("Exception queue items", metrics["exception_queue_size"]),
        (
            "Queue as % of population",
            f"{metrics['exception_queue_pct_of_population']:.1f}%",
        ),
        ("Audit log entries", metrics.get("audit_entries", "")),
        ("Analysis date", metrics.get("analysis_date", "")),
        ("Seed", metrics.get("seed", "")),
    ]


def _flatten_metrics(metrics: dict[str, Any]) -> list[tuple[str, Any]]:
    """Recursively flatten the metrics document for the Impact_Metrics sheet."""
    rows: list[tuple[str, Any]] = []

    def walk(prefix: str, value: Any) -> None:
        """Recurse through nested dictionaries, flattening leaves into rows."""
        if isinstance(value, dict):
            for nested_key, nested_value in value.items():
                walk(f"{prefix}.{nested_key}" if prefix else str(nested_key), nested_value)
        elif isinstance(value, list):
            rows.append((prefix, f"{len(value)} items"))
        else:
            rows.append((prefix, value))

    walk("", metrics)
    return rows


def build_workbook(settings: Settings) -> Path:
    """Write ``out/findings_pack.xlsx`` with all five reviewer sheets.

    Args:
        settings: Supplies paths.

    Returns:
        The workbook path.
    """
    metrics = load_impact(settings)
    matrix = control_matrix_frame(settings)
    register = pd.read_csv(settings.risk_register_path)
    queue = (
        pd.read_csv(settings.exception_queue_path)
        if settings.exception_queue_path.exists()
        else pd.DataFrame()
    )

    workbook = Workbook()
    summary = workbook.active
    summary.title = "Executive_Summary"
    summary.append(["Metric", "Value"])
    for label, value in _executive_rows(metrics):
        summary.append([label, value])
    _style_sheet(summary)

    risk_sheet = workbook.create_sheet("Risk_Register")
    register_columns = [
        "partner_id",
        "legal_name",
        "channel",
        "risk_score",
        "risk_tier",
        "finding_count",
        "top_control_ids",
        "cited_evidence",
    ]
    risk_sheet.append(register_columns)
    for row in register[register_columns].itertuples(index=False):
        risk_sheet.append(list(row))
    _style_sheet(risk_sheet)
    if len(register) > 0:
        last_row = len(register) + 1
        for tier, fill in _TIER_FILLS.items():
            risk_sheet.conditional_formatting.add(
                f"A2:H{last_row}",
                FormulaRule(formula=[f'$E2="{tier}"'], fill=fill),
            )

    queue_sheet = workbook.create_sheet("Exception_Queue")
    queue_columns = (
        list(queue.columns)
        if not queue.empty
        else [
            "priority",
            "partner_id",
            "doc_id",
            "doc_type",
            "issue",
            "evidence",
            "confidence",
            "suggested_action",
            "reviewer_decision",
            "reviewer_notes",
            "partner_legal_name",
        ]
    )
    queue_sheet.append(queue_columns)
    if not queue.empty:
        for row in queue[queue_columns].itertuples(index=False):
            queue_sheet.append(list(row))
    _style_sheet(queue_sheet)

    matrix_sheet = workbook.create_sheet("Control_Matrix")
    matrix_sheet.append(list(matrix.columns))
    for row in matrix.itertuples(index=False):
        matrix_sheet.append(list(row))
    _style_sheet(matrix_sheet)

    impact_sheet = workbook.create_sheet("Impact_Metrics")
    impact_sheet.append(["Metric", "Value"])
    for label, value in _flatten_metrics(metrics):
        impact_sheet.append([label, value])
    _style_sheet(impact_sheet)

    path = settings.out_dir / "findings_pack.xlsx"
    workbook.save(path)
    logger.info("wrote findings workbook to %s", path)
    return path


def build_recommendations(metrics: dict[str, Any]) -> list[dict[str, str]]:
    """Derive three problem -> recommendation -> impact items from real metrics.

    Args:
        metrics: Output of the impact analysis.

    Returns:
        Three recommendation dictionaries with ``problem``, ``recommendation``
        and ``expected_impact`` keys.
    """
    baseline = metrics["baseline"]
    automated = metrics["automated"]
    return [
        {
            "problem": (
                f"Sampling {baseline['sampled_partners']} of {metrics['population']} partners "
                f"found only {baseline['recall'] * 100:.1f}% of seeded failures, leaving "
                f"{metrics['exceptions_caught_manual_missed']} undetected across "
                f"{len(metrics['exception_partner_ids'])} partners."
            ),
            "recommendation": (
                "Run all eight controls on 100% of partners every day, keeping the same "
                "seeded thresholds and evidence capture."
            ),
            "expected_impact": (
                f"Recall rises to {automated['recall'] * 100:.1f}% "
                f"(+{metrics['recall_gain_pct_points']:.1f} points) and precision reaches "
                f"{automated['precision'] * 100:.1f}%."
            ),
        },
        {
            "problem": (
                f"Manual artifact review consumed {baseline['total_minutes']:,.0f} minutes "
                f"per cycle and still only covered a sample."
            ),
            "recommendation": (
                "Route only exceptions to people: sanctions, duplicate, name-mismatch and "
                "unreadable-document items go to the queue with cited evidence and a "
                "suggested action."
            ),
            "expected_impact": (
                f"Reviewer effort falls to {automated['total_minutes']:,.0f} minutes, saving "
                f"{metrics['manual_review_minutes_saved']:,.0f} minutes "
                f"({metrics['manual_review_minutes_saved_pct']:.1f}%) while the queue stays at "
                f"{metrics['exception_queue_size']} items."
            ),
        },
        {
            "problem": (
                f"Manual sampling takes {baseline['cycle_days_per_partner']:.2f} business days "
                "per partner on average, so risk decisions lag the lifecycle."
            ),
            "recommendation": (
                "Deploy the control run as a scheduled Lambda-style job and record every "
                "automated and human decision in the append-only audit log."
            ),
            "expected_impact": (
                f"Cycle time falls {metrics['cycle_time_reduction_pct']:.1f}% to "
                f"{automated['cycle_days_per_partner']:.3f} business days per partner, with "
                f"{metrics.get('audit_entries', '')} auditable decisions in this run."
            ),
        },
    ]


def build_exec_slides(settings: Settings) -> Path:
    """Write ``out/executive_summary.pptx`` with four slides.

    Args:
        settings: Supplies paths.

    Returns:
        The presentation path.
    """
    metrics = load_impact(settings)
    register = pd.read_csv(settings.risk_register_path)
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    blank = presentation.slide_layouts[6]

    def text_box(slide: Any, left: float, top: float, width: float, height: float) -> Any:
        """Add a positioned, word-wrapped text box to a slide."""
        return slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))

    def add_bullets(slide: Any, lines: list[str], top: float = 1.6, size: int = 16) -> None:
        """Render lines as a bulleted text frame on the slide."""
        box = text_box(slide, 0.7, top, 12.0, 5.4)
        frame = box.text_frame
        frame.word_wrap = True
        for index, line in enumerate(lines):
            paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
            paragraph.text = line
            paragraph.font.size = Pt(size)
            paragraph.space_after = Pt(8)

    # 1. Title
    slide = presentation.slides.add_slide(blank)
    title = text_box(slide, 0.8, 2.2, 11.8, 1.2)
    title.text_frame.text = "PartnerOnboardRisk"
    title.text_frame.paragraphs[0].font.size = Pt(40)
    title.text_frame.paragraphs[0].font.bold = True
    subtitle = text_box(slide, 0.8, 3.5, 11.8, 1.4)
    subtitle.text_frame.text = (
        "Automated onboarding-to-collections risk controls with human review\n"
        f"Analysis date {metrics.get('analysis_date')} | seed {metrics.get('seed')}"
    )
    subtitle.text_frame.paragraphs[0].font.size = Pt(20)

    # 2. Headline numbers
    slide = presentation.slides.add_slide(blank)
    heading = text_box(slide, 0.7, 0.5, 11.9, 0.8)
    heading.text_frame.text = "Headline impact"
    heading.text_frame.paragraphs[0].font.size = Pt(30)
    heading.text_frame.paragraphs[0].font.bold = True
    baseline = metrics["baseline"]
    automated = metrics["automated"]
    add_bullets(
        slide,
        [
            f"Partners checked: {metrics['population']} "
            f"(manual sample: {baseline['sampled_partners']})",
            f"Recall: {baseline['recall'] * 100:.1f}% manual -> "
            f"{automated['recall'] * 100:.1f}% automated",
            f"Precision: {baseline['precision'] * 100:.1f}% manual -> "
            f"{automated['precision'] * 100:.1f}% automated",
            f"Failures the sample missed: {metrics['exceptions_caught_manual_missed']} across "
            f"{len(metrics['exception_partner_ids'])} partners",
            f"Reviewer minutes saved: {metrics['manual_review_minutes_saved']:,.0f} "
            f"({metrics['manual_review_minutes_saved_pct']:.1f}%)",
            f"Cycle-time reduction: {metrics['cycle_time_reduction_pct']:.1f}%",
            f"Human review queue: {metrics['exception_queue_size']} items "
            f"({metrics['exception_queue_pct_of_population']:.1f}% of partners)",
        ],
    )

    # 3. Top five partner exceptions
    slide = presentation.slides.add_slide(blank)
    heading = text_box(slide, 0.7, 0.5, 11.9, 0.8)
    heading.text_frame.text = "Top 5 partner exceptions"
    heading.text_frame.paragraphs[0].font.size = Pt(30)
    heading.text_frame.paragraphs[0].font.bold = True
    lines = []
    for row in register.head(5).itertuples(index=False):
        evidence = str(row.cited_evidence)[:190]
        lines.append(
            f"{row.partner_id} | {row.risk_tier} ({row.risk_score:.1f}) | "
            f"{row.finding_count} findings\n{evidence}"
        )
    add_bullets(slide, lines, top=1.5, size=13)

    # 4. Recommendations
    slide = presentation.slides.add_slide(blank)
    heading = text_box(slide, 0.7, 0.5, 11.9, 0.8)
    heading.text_frame.text = "Three recommendations"
    heading.text_frame.paragraphs[0].font.size = Pt(30)
    heading.text_frame.paragraphs[0].font.bold = True
    lines = []
    for index, item in enumerate(build_recommendations(metrics), start=1):
        lines.append(f"{index}. Problem: {item['problem']}")
        lines.append(f"   Recommendation: {item['recommendation']}")
        lines.append(f"   Expected impact: {item['expected_impact']}")
    add_bullets(slide, lines, top=1.4, size=12)

    path = settings.out_dir / "executive_summary.pptx"
    presentation.save(path)
    logger.info("wrote executive slides to %s", path)
    return path


def build_all(settings: Settings) -> dict[str, Path]:
    """Build the control matrix, workbook and executive slides.

    Args:
        settings: Supplies paths.

    Returns:
        Mapping of artifact name to path.
    """
    matrix = build_control_matrix(settings)
    workbook = build_workbook(settings)
    slides = build_exec_slides(settings)
    return {
        "control_matrix_xlsx": matrix["xlsx"],
        "control_matrix_md": matrix["markdown"],
        "findings_pack_xlsx": workbook,
        "executive_summary_pptx": slides,
    }


def verify_workbook_sheets(path: Path) -> list[str]:
    """Return the sheet names in a saved workbook (used by tests)."""
    workbook = load_workbook(path, read_only=True)
    try:
        return list(workbook.sheetnames)
    finally:
        workbook.close()
