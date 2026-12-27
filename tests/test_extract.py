"""Tests for the stub/LLM extraction layer."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pandas as pd
import pytest

from partnerrisk.config import get_settings
from partnerrisk.extract import (
    LLMExtractor,
    StubExtractor,
    extract_all,
    get_extractor,
)

W9_TEXT = (
    "IRS Form W-9 (Rev. October 2024).\n"
    "Taxpayer name: Cobalt Ridge Telecom LLC\n"
    "Business name/disregarded entity: Cobalt Ridge\n"
    "Taxpayer identification number: 42-1234567\n"
    "Signed by: Dana Whitfield\n"
    "Date: 2025-02-03\n"
    "Certification: under penalties of perjury."
)

COI_TEXT = (
    "Certificate of insurance.\n"
    "Insured name: Juniper Field Wireless Corp.\n"
    "Taxpayer identification number: 11-7654321\n"
    "Policy effective: 2025-01-10\n"
    "Expiry date: 2027-01-09\n"
    "Signed by: Marcus Lee"
)


def make_doc(
    doc_id: str = "DOC00001",
    partner_id: str = "P0001",
    doc_type: str = "W9",
    raw_text: str = W9_TEXT,
    file_state: str = "received",
) -> dict[str, object]:
    """Build a minimal document row for extraction tests."""
    return {
        "doc_id": doc_id,
        "partner_id": partner_id,
        "doc_type": doc_type,
        "raw_text": raw_text,
        "file_state": file_state,
        "submitted_date": "2025-02-03",
        "expiry_date": "2027-02-03" if doc_type != "W9" else None,
    }


def test_stub_extracts_correct_fields() -> None:
    """The stub pulls the exact legal name, tax id and signature from a W-9."""
    result = StubExtractor().extract(make_doc())
    assert result.extracted_legal_name == "Cobalt Ridge Telecom LLC"
    assert result.extracted_tax_id == "42-1234567"
    assert result.signature_present is True
    assert result.confidence >= 0.9
    assert result.extractor_name == "stub"


def test_stub_extracts_expiry_for_coi() -> None:
    """Expiry-bearing documents expose their expiry date."""
    result = StubExtractor().extract(make_doc(doc_type="INSURANCE_COI", raw_text=COI_TEXT))
    assert result.extracted_expiry_date == "2027-01-09"
    assert result.extracted_legal_name == "Juniper Field Wireless Corp."
    assert result.confidence >= 0.9


def test_illegible_gets_low_confidence() -> None:
    """An illegible scan is below the 0.80 review threshold."""
    doc = make_doc(raw_text="Scan quality: ILLEGIBLE. Document text could not be recovered.")
    result = StubExtractor().extract(doc)
    assert result.confidence == pytest.approx(0.2)
    assert result.extracted_legal_name == ""
    assert "illegible" in result.notes.lower()


def test_missing_document_has_zero_confidence() -> None:
    """A missing document cannot yield fields or confidence."""
    result = StubExtractor().extract(make_doc(raw_text="", file_state="missing"))
    assert result.confidence == 0.0
    assert result.signature_present is False


class _ExplodingCompletions:
    def create(self, **_: object) -> None:
        raise RuntimeError("simulated API outage")


class _ExplodingClient:
    chat = SimpleNamespace(completions=_ExplodingCompletions())


def test_llm_falls_back_to_stub_when_client_raises() -> None:
    """Any LLM failure degrades to the deterministic stub after retries."""
    settings = get_settings(llm_max_retries=2)
    extractor = LLMExtractor(settings=settings, client=_ExplodingClient())
    result = extractor.extract(make_doc())
    assert result.extractor_name == "stub_fallback"
    assert result.extracted_legal_name == "Cobalt Ridge Telecom LLC"
    assert "LLM unavailable" in result.notes


def test_llm_falls_back_on_malformed_json() -> None:
    """Malformed JSON is treated as a failure, not as a partial extraction."""

    class _BadJsonCompletions:
        def create(self, **_: object) -> object:
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))]
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=_BadJsonCompletions()))
    extractor = LLMExtractor(settings=get_settings(llm_max_retries=0), client=client)
    result = extractor.extract(make_doc())
    assert result.extractor_name == "stub_fallback"


def test_llm_success_uses_model_output() -> None:
    """A valid JSON response is mapped onto the extraction result."""

    class _GoodCompletions:
        def create(self, **_: object) -> object:
            payload = {
                "legal_name": "Cobalt Ridge Telecom LLC",
                "tax_id": "42-1234567",
                "expiry_date": None,
                "signature_present": True,
                "confidence": 0.93,
            }
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))]
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=_GoodCompletions()))
    extractor = LLMExtractor(settings=get_settings(), client=client)
    result = extractor.extract(make_doc())
    assert result.extractor_name == "llm"
    assert result.confidence == pytest.approx(0.93)


def test_get_extractor_needs_a_key_for_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that asks for the model must not report stub results."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        get_extractor("llm")
    assert isinstance(get_extractor("stub"), StubExtractor)
    with pytest.raises(ValueError):
        get_extractor("magic")


def test_extract_all_one_row_per_document() -> None:
    """extract_all preserves document cardinality and adds review context."""
    docs = pd.DataFrame(
        [make_doc(), make_doc(doc_id="DOC00002", doc_type="INSURANCE_COI", raw_text=COI_TEXT)]
    )
    frame = extract_all(docs, StubExtractor())
    assert len(frame) == 2
    assert set(frame["doc_id"]) == {"DOC00001", "DOC00002"}
    assert {"file_state", "source_excerpt", "confidence"}.issubset(frame.columns)
