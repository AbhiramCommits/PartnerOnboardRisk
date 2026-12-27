"""The reworded documents carry the same facts, and the rules cannot read them."""

from __future__ import annotations

from pathlib import Path

from partnerrisk.config import get_settings
from partnerrisk.datagen import generate_dataset
from partnerrisk.extract import StubExtractor, extract_all
from partnerrisk.reworded import BLANK, reword, true_fields


def test_reworded_documents_keep_the_facts(tmp_path: Path) -> None:
    frames = generate_dataset(get_settings(n_partners=60, out_dir=tmp_path))
    docs, truth = reword(frames)
    texts = docs.set_index("doc_id")["raw_text"]
    for row in truth.itertuples():
        assert row.legal_name in texts[row.doc_id]
        assert row.tax_id in texts[row.doc_id]
        assert (BLANK in texts[row.doc_id]) is not row.signed
    unread = docs["file_state"] != "received"
    assert (docs[unread]["raw_text"] == frames["onboarding_docs"][unread]["raw_text"]).all()


def test_rules_read_their_own_templates_only(tmp_path: Path) -> None:
    frames = generate_dataset(get_settings(n_partners=60, out_dir=tmp_path))
    truth = true_fields(frames)
    names = truth.set_index("doc_id")["legal_name"]

    plain = extract_all(frames["onboarding_docs"], StubExtractor()).set_index("doc_id")
    assert (plain.loc[names.index, "extracted_legal_name"] == names).all()

    reworded = extract_all(reword(frames)[0], StubExtractor()).set_index("doc_id")
    assert (reworded.loc[names.index, "extracted_legal_name"] == "").all()
