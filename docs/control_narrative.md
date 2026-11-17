# Control narrative

One paragraph per control, in business language. Each states what the control
prevents, what evidence it cites, and who acts on it. The technical mapping is
in `out/control_matrix.md` and `sql/`.

## CTRL_DOC_MISSING — Required onboarding documents present

This control stops a partner being activated on an incomplete pack. It checks
every partner against the five required documents (W-9, business licence,
insurance certificate of authority, signed dealer agreement and bank letter) and
treats a row marked `missing` the same as an absent document. Evidence cites the
document type and its state. Onboarding Operations acts on the finding by
requesting the missing document; the partner cannot transact until it lands.

## CTRL_DOC_EXPIRED — Onboarding documents unexpired

This control stops the business trading with a partner whose licence or insurance
has lapsed. It compares each expiry date with the fixed analysis date and
escalates severity once a document has been expired for more than 90 days.
Evidence cites the document type, the expiry date and the exact number of days
expired. Onboarding Operations either obtains a renewal or suspends ordering.

## CTRL_NAME_MISMATCH — Document legal name agrees with the partner master

This control catches typo, alias and altered-name submissions before they become
an unverifiable vendor record or a payment-diversion route. It compares the legal
name extracted from each document with the partner master using a normalised
`SequenceMatcher` similarity; anything below 0.90 is a finding. Evidence quotes
both names and the similarity score. Vendor Compliance obtains a corrected
document or records why the alias is legitimate.

## CTRL_DUPLICATE_ENTITY — No duplicate partner entity

This control stops a second record for the same legal entity, which would split
credit exposure and let a partner double-dip commissions or credit limits. It
joins partners on a shared tax identifier or on identical normalised legal names,
so punctuation-only differences are caught. Evidence cites the other partner and
the matching key. Vendor Compliance investigates and merges or closes the
duplicate, preserving the audit trail.

## CTRL_SANCTIONS — Sanctions and watchlist screening

This control prevents onboarding a restricted counterparty. It screens both the
legal and DBA name against the bundled watchlist using a 0.85 similarity
threshold and returns the best matching entry with its score. A match is always
Critical and always human-reviewed; the automation never clears a hit itself.
Compliance acts on the finding and documents the clearance or rejection.

## CTRL_SOD_CONFLICT — Segregation of duties in ordering

This control prevents one person from creating and approving the same order, and
prevents a user holding both order-entry and invoice-approval roles. It checks
order creator/approver pairs and active role combinations across ORDER_PORTAL and
INVOICE_HUB. Evidence cites the order or the conflicting roles and user id.
Internal Controls removes the excess permission or reassigns the approval.

## CTRL_DORMANT_ACCESS — No dormant active access

This control shrinks the account-takeover and insider-risk surface by finding
active grants that have not been used for 90 days, including grants that have
never been used and are older than 90 days. Evidence cites the grant, system,
user and days inactive. Identity & Access Management revokes the grant or
confirms a documented business need.

## CTRL_COLLECTIONS_RISK — Concentrated overdue receivables

This control gives Credit & Collections an early warning before an unpaid balance
becomes a loss. It groups unpaid invoices more than 60 days past due by partner
and raises severity as the concentrated balance grows (Medium below $50k, High
from $50k, Critical from $100k). Evidence cites the invoice count, total balance
and oldest days-past-due. Credit & Collections sets a payment plan, holds new
orders or escalates the account.
