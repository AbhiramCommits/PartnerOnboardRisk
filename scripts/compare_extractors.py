#!/usr/bin/env python
"""Compare the rule-based extractor with the model on the same documents.

Two sets: the generated documents, and the same facts in another wording. Writes
results/extraction.json, results/extraction.md and every model answer.

    OPENAI_API_KEY=... OPENAI_BASE_URL=... OPENAI_MODEL=... python scripts/compare_extractors.py
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from partnerrisk.config import DOC_TYPES_WITH_EXPIRY, get_settings  # noqa: E402
from partnerrisk.controls import run_all_controls  # noqa: E402
from partnerrisk.datagen import generate_dataset  # noqa: E402
from partnerrisk.db import build_db, connect  # noqa: E402
from partnerrisk.extract import Extractor, LLMExtractor, StubExtractor, extract_all  # noqa: E402
from partnerrisk.review import NEEDS_HUMAN_REVIEW, route  # noqa: E402
from partnerrisk.reworded import reword, true_fields  # noqa: E402
from partnerrisk.screening import partner_signal_flags  # noqa: E402

RESULTS = ROOT / "results"
# DeepSeek flash, US dollars per million tokens, off-peak on 2026-12-27.
PRICE = {"input": 0.15, "cached": 0.003, "output": 0.60}


def share(hits: pd.Series) -> dict[str, Any]:
    return {"right": int(hits.sum()), "of": len(hits), "rate": round(float(hits.mean()), 4)}


def score(extractions: pd.DataFrame, truth: pd.DataFrame, frames: dict, settings) -> dict:
    """Field accuracy on readable documents, then the effect on control and queue."""
    read = truth.merge(extractions.drop(columns=["partner_id", "doc_type"]), on="doc_id")
    dated = read[read["doc_type"].isin(DOC_TYPES_WITH_EXPIRY)]
    signed = read[read["doc_type"].isin(["W9", "SIGNED_DEALER_AGREEMENT"])]
    unreadable = extractions[extractions["file_state"] == "illegible"]

    flags = partner_signal_flags(frames["partners"], frames["onboarding_docs"], settings)
    routed = route(extractions, settings, partners_df=frames["partners"], flags_df=flags)
    conn = connect(settings)
    try:
        findings = run_all_controls(conn, extractions, settings)
    finally:
        conn.close()
    seeded = frames["seeded_failures"]
    real = set(seeded.loc[seeded["failure_type"] == "NAME_MISMATCH", "partner_id"])
    found = set(findings.loc[findings["control_id"] == "CTRL_NAME_MISMATCH", "partner_id"])
    return {
        "legal_name": share(read["extracted_legal_name"] == read["legal_name"]),
        "tax_id": share(read["extracted_tax_id"] == read["tax_id"]),
        "expiry_date": share(dated["extracted_expiry_date"] == dated["expiry_date"]),
        "signature": share(signed["signature_present"] == signed["signed"]),
        "unreadable_with_invented_values": int(
            (unreadable[["extracted_legal_name", "extracted_tax_id"]] != "").any(axis=1).sum()
        ),
        "unreadable": len(unreadable),
        "name_mismatch": {
            "real": len(real), "found": len(real & found), "false_alarms": len(found - real)
        },
        "sent_to_review": int((routed["disposition"] == NEEDS_HUMAN_REVIEW).sum()),
        "read_by_stub_after_model_failed": int(
            (extractions["extractor_name"] == "stub_fallback").sum()
        ),
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Rule-based and model extraction",
        "",
        f"Model: {report['model']}, {report['measured_on']}. "
        f"{report['documents']} documents, {report['readable']} readable.",
    ]
    for title, part in report["sets"].items():
        both = [part["stub"], part["llm"]]
        lines += ["", f"## {title}", "", "| | Rules | Model |", "|---|---:|---:|"]
        for label, key in (
            ("Legal name right", "legal_name"), ("Tax ID right", "tax_id"),
            ("Expiry date right", "expiry_date"), ("Signature right", "signature"),
        ):
            cells = [f"{x[key]['rate']:.1%} ({x[key]['right']} of {x[key]['of']})" for x in both]
            lines.append(f"| {label} | {cells[0]} | {cells[1]} |")
        rows = {
            "Name mismatches found": [
                f"{x['name_mismatch']['found']} of {x['name_mismatch']['real']}" for x in both
            ],
            "False name alarms": [x["name_mismatch"]["false_alarms"] for x in both],
            "Unreadable scans with invented values": [
                f"{x['unreadable_with_invented_values']} of {x['unreadable']}" for x in both
            ],
            "Documents sent to review": [x["sent_to_review"] for x in both],
            "Model failed, rules used instead": ["-", both[1]["read_by_stub_after_model_failed"]],
            "Median time per document": ["under 1 ms", f"{both[1]['median_seconds']:.1f} s"],
            "Cost per 1,000 documents": ["$0", f"${both[1]['usd_per_1000_documents']:.2f}"],
        }
        lines += [f"| {label} | {a} | {b} |" for label, (a, b) in rows.items()]
    return "\n".join(lines) + "\n"


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        settings = get_settings(out_dir=Path(folder))
        frames = generate_dataset(settings)
        build_db(frames, settings)
        plain = (frames["onboarding_docs"], true_fields(frames))
        calls: list[dict[str, float]] = []
        model = LLMExtractor(settings, on_call=calls.append)
        report: dict[str, Any] = {
            "model": model.model,
            "measured_on": date.today().isoformat(),
            "documents": len(plain[0]),
            "readable": len(plain[1]),
            "sets": {},
        }
        for title, (docs, truth) in {
            "Generated documents": plain, "Reworded documents": reword(frames)
        }.items():
            part = {}
            extractors: dict[str, Extractor] = {"stub": StubExtractor(), "llm": model}
            for name, extractor in extractors.items():
                calls.clear()
                answers = extract_all(docs, extractor)
                part[name] = score(answers, truth, frames, settings)
                if name == "stub":
                    continue
                cost = sum(
                    (c["input"] - c["cached"]) * PRICE["input"] + c["cached"] * PRICE["cached"]
                    + c["output"] * PRICE["output"]
                    for c in calls
                ) / 1e6
                part[name] |= {
                    "model_calls": len(calls),
                    "median_seconds": round(statistics.median(c["seconds"] for c in calls), 2),
                    "usd_per_1000_documents": round(1000 * cost / len(calls), 4),
                }
                answers.drop(columns=["source_excerpt"]).to_csv(
                    RESULTS / f"model_answers_{title.split()[0].lower()}.csv", index=False
                )
            report["sets"][title] = part
    (RESULTS / "extraction.json").write_text(json.dumps(report, indent=2) + "\n")
    (RESULTS / "extraction.md").write_text(markdown(report))
    print(markdown(report))


if __name__ == "__main__":
    main()
