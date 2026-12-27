"""Pluggable document extraction with an offline-first deterministic fallback.

Telecom partners submit five kinds of onboarding documents. Reading them is the
first automated checkpoint. The stub extractor is the default and runs with no
network access; the LLM extractor is an optional accelerator that must never be
a single point of failure, so any error falls back to the stub.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import Any, Protocol

import pandas as pd

from .config import DOC_TYPES_WITH_EXPIRY, Settings, get_settings

logger = logging.getLogger(__name__)

_NAME_PATTERN = re.compile(
    r"^(?:Taxpayer name|Licensee legal name|Insured name|Dealer legal name|"
    r"Account holder):\s*(.+)$",
    re.MULTILINE,
)
_TAX_ID_PATTERN = re.compile(
    r"^Taxpayer identification number:\s*([0-9]{2}-[0-9]{7})$", re.MULTILINE
)
_EXPIRY_PATTERN = re.compile(r"^Expiry date:\s*(\d{4}-\d{2}-\d{2})$", re.MULTILINE)
_SIGNATURE_PATTERN = re.compile(r"^Signed by:\s*(.+)$", re.MULTILINE)

_SIGNATURE_REQUIRED = ("W9", "SIGNED_DEALER_AGREEMENT")

_LLM_SYSTEM_PROMPT = (
    "You extract fields from telecom partner onboarding documents. "
    "Return ONLY a JSON object with exactly these keys: "
    '{"legal_name": string, "tax_id": string, "expiry_date": string or null, '
    '"signature_present": boolean, "confidence": number between 0 and 1}. '
    "legal_name is the partner the document is about, not the carrier, bank or "
    "insurance agency. Copy the name and tax id exactly. Write expiry_date as "
    "YYYY-MM-DD. signature_present is about the partner's side; a blank line is "
    "not a signature. Never invent a value; use an empty "
    "string when the document does not contain it. Confidence below 0.8 means a "
    "human should review the extraction."
)


@dataclass
class ExtractionResult:
    """One document's extracted fields and the extractor's calibrated confidence."""

    partner_id: str
    doc_id: str
    doc_type: str
    extracted_legal_name: str
    extracted_tax_id: str
    extracted_expiry_date: str | None
    signature_present: bool
    confidence: float
    extractor_name: str
    notes: str


class Extractor(Protocol):
    """Minimal interface implemented by the stub and LLM extractors."""

    name: str

    def extract(self, doc: Mapping[str, Any]) -> ExtractionResult:
        """Extract fields from one document row."""
        ...


def required_fields(doc_type: str) -> tuple[str, ...]:
    """Return the field names that must be present for a doc type to auto-accept."""
    fields = ["extracted_legal_name", "extracted_tax_id"]
    if doc_type in DOC_TYPES_WITH_EXPIRY:
        fields.append("extracted_expiry_date")
    if doc_type in _SIGNATURE_REQUIRED:
        fields.append("signature_present")
    return tuple(fields)


def _clean(value: str | None) -> str:
    """Strip a captured regex group, returning an empty string for no match."""
    return (value or "").strip()


class StubExtractor:
    """Deterministic regex extractor used offline and as the LLM fallback.

    Confidence is deliberately calibrated, not fixed: missing fields and
    unreadable scans lower it below the human-review threshold so weak
    extractions never auto-accept.
    """

    name = "stub"

    def extract(self, doc: Mapping[str, Any]) -> ExtractionResult:
        """Parse a document body with line-anchored regular expressions.

        Args:
            doc: A row from ``onboarding_docs``.

        Returns:
            An :class:`ExtractionResult` with per-field values and notes.
        """
        raw_text = str(doc.get("raw_text") or "")
        file_state = str(doc.get("file_state") or "received")
        doc_type = str(doc.get("doc_type") or "")
        notes: list[str] = []

        if file_state == "missing" or not raw_text.strip():
            return ExtractionResult(
                partner_id=str(doc["partner_id"]),
                doc_id=str(doc["doc_id"]),
                doc_type=doc_type,
                extracted_legal_name="",
                extracted_tax_id="",
                extracted_expiry_date=None,
                signature_present=False,
                confidence=0.0,
                extractor_name=self.name,
                notes="Document not provided (file_state=missing); nothing to extract",
            )

        illegible = file_state == "illegible" or "ILLEGIBLE" in raw_text.upper()
        if illegible:
            return ExtractionResult(
                partner_id=str(doc["partner_id"]),
                doc_id=str(doc["doc_id"]),
                doc_type=doc_type,
                extracted_legal_name="",
                extracted_tax_id="",
                extracted_expiry_date=None,
                signature_present=False,
                confidence=0.2,
                extractor_name=self.name,
                notes="Scan marked illegible; no fields recoverable",
            )

        name_match = _NAME_PATTERN.search(raw_text)
        tax_match = _TAX_ID_PATTERN.search(raw_text)
        expiry_match = _EXPIRY_PATTERN.search(raw_text)
        signature_match = _SIGNATURE_PATTERN.search(raw_text)

        name = _clean(name_match.group(1) if name_match else "")
        tax_id = _clean(tax_match.group(1) if tax_match else "")
        expiry = _clean(expiry_match.group(1) if expiry_match else "") or None
        signature_value = _clean(signature_match.group(1) if signature_match else "")
        signature = bool(signature_value) and signature_value.upper() not in {"N/A", "NONE"}

        confidence = 0.95
        if not name:
            confidence -= 0.25
            notes.append("legal name not found")
        if not tax_id:
            confidence -= 0.25
            notes.append("tax id not found")
        if doc_type in DOC_TYPES_WITH_EXPIRY and not expiry:
            confidence -= 0.15
            notes.append("expiry date not found")
        if doc_type in _SIGNATURE_REQUIRED and not signature:
            confidence -= 0.20
            notes.append("signature missing")
        if not notes:
            notes.append("all expected fields parsed")

        return ExtractionResult(
            partner_id=str(doc["partner_id"]),
            doc_id=str(doc["doc_id"]),
            doc_type=doc_type,
            extracted_legal_name=name,
            extracted_tax_id=tax_id,
            extracted_expiry_date=expiry,
            signature_present=signature,
            confidence=round(max(0.0, min(1.0, confidence)), 2),
            extractor_name=self.name,
            notes="; ".join(notes),
        )


class LLMExtractor:
    """OpenAI-compatible extractor with retries and a stub safety net.

    The client is injected for tests. In production it is constructed lazily so
    the ``openai`` import only happens when an LLM run is actually requested.
    """

    name = "llm"

    def __init__(
        self,
        settings: Settings | None = None,
        client: Any | None = None,
        fallback: Extractor | None = None,
        on_call: Callable[[dict[str, float]], None] | None = None,
    ) -> None:
        """Create the extractor.

        Args:
            settings: Model name and retry count; defaults are used when omitted.
            client: Pre-built OpenAI-compatible client (tests inject a fake).
            fallback: Extractor used on any error; defaults to :class:`StubExtractor`.
            on_call: Receives the time and token counts of every model call.
        """
        self.settings = settings or get_settings()
        self.model = os.environ.get("OPENAI_MODEL") or self.settings.llm_model
        self._on_call = on_call
        # DeepSeek thinks by default, which copying a few fields does not need.
        self._options: dict[str, Any] = (
            {"extra_body": {"thinking": {"type": "disabled"}}}
            if self.model.startswith("deepseek")
            else {}
        )
        self.fallback = fallback or StubExtractor()
        if client is not None:
            self._client = client
        else:  # pragma: no cover - exercised only with a live API key
            from openai import OpenAI

            api_key = os.environ.get("OPENAI_API_KEY", "")
            base_url = os.environ.get("OPENAI_BASE_URL") or None
            self._client = OpenAI(api_key=api_key, base_url=base_url)

    def _call_model(self, doc: Mapping[str, Any]) -> dict[str, Any]:
        """Make one chat-completion call and return the parsed JSON payload."""
        started = time.perf_counter()
        response = self._client.chat.completions.create(
            **self._options,
            model=self.model,
            temperature=0,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": _LLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Doc type: {doc.get('doc_type')}\n"
                        f"File state: {doc.get('file_state')}\n"
                        f"Document body:\n{doc.get('raw_text', '')}"
                    ),
                },
            ],
        )
        if self._on_call is not None:
            usage = response.usage
            details = usage.prompt_tokens_details
            self._on_call(
                {
                    "seconds": time.perf_counter() - started,
                    "input": usage.prompt_tokens,
                    "cached": (details.cached_tokens if details else 0) or 0,
                    "output": usage.completion_tokens,
                }
            )
        content = response.choices[0].message.content
        data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("LLM response was not a JSON object")
        required_keys = {"legal_name", "tax_id", "confidence"}
        if not required_keys <= set(data):
            raise ValueError(f"LLM response missing keys: {sorted(required_keys - set(data))}")
        return data

    def extract(self, doc: Mapping[str, Any]) -> ExtractionResult:
        """Extract with the model; fall back to the stub after retries fail."""
        if not str(doc.get("raw_text") or "").strip():
            result = self.fallback.extract(doc)
            result.extractor_name = "no_document"
            return result
        last_error: Exception | None = None
        for attempt in range(self.settings.llm_max_retries + 1):
            try:
                data = self._call_model(doc)
                confidence = float(data.get("confidence", 0.0))
                result = ExtractionResult(
                    partner_id=str(doc["partner_id"]),
                    doc_id=str(doc["doc_id"]),
                    doc_type=str(doc.get("doc_type") or ""),
                    extracted_legal_name=str(data.get("legal_name") or "").strip(),
                    extracted_tax_id=str(data.get("tax_id") or "").strip(),
                    extracted_expiry_date=(
                        str(data["expiry_date"]).strip() if data.get("expiry_date") else None
                    ),
                    signature_present=data.get("signature_present") is True,
                    confidence=round(max(0.0, min(1.0, confidence)), 2),
                    extractor_name=self.name,
                    notes="extracted by LLM (temperature=0)",
                )
                return result
            except Exception as exc:  # noqa: BLE001 - any failure must fall back
                last_error = exc
                logger.warning(
                    "LLM extraction failed for %s (attempt %d): %s",
                    doc.get("doc_id"),
                    attempt + 1,
                    exc,
                )

        result = self.fallback.extract(doc)
        result.extractor_name = "stub_fallback"
        result.notes = f"LLM unavailable ({type(last_error).__name__}); {result.notes}"
        return result


def get_extractor(name: str = "stub", settings: Settings | None = None) -> Extractor:
    """Return the requested extractor.

    Args:
        name: ``stub`` (default) or ``llm``.
        settings: Configuration for the LLM model and retries.

    Returns:
        An extractor instance.

    Raises:
        ValueError: For an unknown name, or for ``llm`` without an API key.
    """
    if name == "stub":
        return StubExtractor()
    if name == "llm":
        if not os.environ.get("OPENAI_API_KEY"):
            raise ValueError("OPENAI_API_KEY is not set; use --extractor stub to run offline")
        return LLMExtractor(settings=settings)
    raise ValueError(f"unknown extractor: {name}")


def extract_all(docs_df: pd.DataFrame, extractor: Extractor) -> pd.DataFrame:
    """Extract every document and return one row per document.

    Adds ``file_state`` and ``source_excerpt`` so downstream human review can
    cite the exact source text without re-reading the warehouse.
    """
    rows: list[dict[str, Any]] = []
    docs = docs_df.to_dict(orient="records")
    # Model calls mostly wait for the network. The openai client is thread-safe.
    with ThreadPoolExecutor(32 if isinstance(extractor, LLMExtractor) else 1) as pool:
        results = list(pool.map(extractor.extract, docs))
    for doc, result in zip(docs, results, strict=True):
        row = asdict(result)
        row["file_state"] = doc.get("file_state")
        row["source_excerpt"] = str(doc.get("raw_text") or "")[:240]
        rows.append(row)

    columns = [
        "partner_id",
        "doc_id",
        "doc_type",
        "extracted_legal_name",
        "extracted_tax_id",
        "extracted_expiry_date",
        "signature_present",
        "confidence",
        "extractor_name",
        "notes",
        "file_state",
        "source_excerpt",
    ]
    frame = pd.DataFrame(rows, columns=columns)
    fallbacks = int((frame["extractor_name"] == "stub_fallback").sum())
    if fallbacks:
        logger.warning("the model failed on %d documents; the stub read them", fallbacks)
    logger.info(
        "extracted %d documents with %s; mean confidence %.3f",
        len(frame),
        getattr(extractor, "name", "unknown"),
        float(frame["confidence"].mean()) if len(frame) else 0.0,
    )
    return frame
