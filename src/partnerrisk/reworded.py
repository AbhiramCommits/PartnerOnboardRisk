"""The generated documents again, with the same facts in a different wording.

The stub's patterns were written for the templates in ``datagen.py``. These
layouts were not used to write them, so they show what happens with a document
that looks different. Each one also names another company or date that must not
be extracted, and one in ten has no signature from the partner.
"""

from __future__ import annotations

import re
from datetime import date

import pandas as pd

BLANK = "______________________"
CARRIER = "Meridian Wireless Distribution Inc."

LAYOUTS = {
    "W9": (
        "REQUEST FOR TAXPAYER INFORMATION\nRequester: {carrier}\n"
        "Name as shown on your income tax return\n    {name}\nTrading as {dba}\n"
        "Employer ID no. {tax_id}\nSignature of U.S. person > {signer}    {submitted}"
    ),
    "BUSINESS_LICENSE": (
        "DEPARTMENT OF COMMERCE - LICENSING DIVISION\n"
        "This certifies that {name}, trading as {dba}, may operate a retail "
        "telecommunications business.\nFEIN {tax_id}. Issued {submitted}. "
        "Valid through {expiry}.\n/s/ {signer}"
    ),
    "INSURANCE_COI": (
        "CERTIFICATE OF LIABILITY INSURANCE\nPRODUCER    Harbor Point Insurance Agency\n"
        "INSURED     {name} (FEIN {tax_id})\nPOLICY EFF  {submitted}\nPOLICY EXP  {expiry}\n"
        "CERTIFICATE HOLDER    {carrier}\nAUTHORIZED REPRESENTATIVE    {signer}"
    ),
    "SIGNED_DEALER_AGREEMENT": (
        "AUTHORIZED DEALER AGREEMENT\nThis agreement is made as of {submitted} between "
        '{carrier} ("Carrier") and {name} ("Dealer"), EIN {tax_id}. It remains in force '
        "until {expiry} unless renewed in writing.\n"
        "For Carrier: Paula Grant\nFor Dealer: {signer}"
    ),
    "BANK_LETTER": (
        "First Harbor Bank\n{submitted}\nTo whom it may concern,\nWe confirm that {name} holds "
        "a business checking account with us in good standing. Tax ID on file: {tax_id}.\n"
        "Sincerely,\n{signer}"
    ),
}


def _written_date(value: object, style: int) -> str:
    day = date.fromisoformat(str(value))
    if style == 0:
        return f"{day:%B} {day.day}, {day.year}"
    if style == 1:
        return f"{day:%m/%d/%Y}"
    return f"{day.day} {day:%b} {day.year}"


def true_fields(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """What each readable generated document says, from the generator's own records."""
    docs = frames["onboarding_docs"].merge(
        frames["partners"][["partner_id", "legal_name", "dba_name", "tax_id"]], on="partner_id"
    )
    seeded = frames["seeded_failures"]
    for row in seeded[seeded["failure_type"] == "NAME_MISMATCH"].itertuples():
        match = re.match(r"(\w+) extracted name '(.+)' differs from", row.detail)
        assert match is not None
        doc_type, name = match.groups()
        chosen = (docs["partner_id"] == row.partner_id) & (docs["doc_type"] == doc_type)
        docs.loc[chosen, "legal_name"] = name
    docs["signed"] = True
    return docs[docs["file_state"] == "received"].reset_index(drop=True)


def reword(frames: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return the documents in the new wording and their true fields."""
    truth = true_fields(frames)
    truth["signed"] = [index % 10 != 0 for index in truth.index]
    texts = {}
    for index, row in enumerate(truth.itertuples()):
        signer = re.search(r"^Signed by: (.+)$", row.raw_text, re.MULTILINE)
        assert signer is not None
        texts[row.doc_id] = LAYOUTS[row.doc_type].format(
            carrier=CARRIER,
            name=row.legal_name,
            dba=row.dba_name,
            tax_id=row.tax_id,
            submitted=_written_date(row.submitted_date, index % 3),
            expiry=_written_date(row.expiry_date, index % 3) if pd.notna(row.expiry_date) else "",
            signer=signer.group(1) if row.signed else BLANK,
        )
    docs = frames["onboarding_docs"].copy()
    docs["raw_text"] = [
        texts.get(doc_id, text)
        for doc_id, text in zip(docs["doc_id"], docs["raw_text"], strict=True)
    ]
    return docs, truth
