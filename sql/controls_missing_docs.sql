-- CTRL_DOC_MISSING: every partner must have all five required onboarding documents.
-- A row with file_state='missing' is treated the same as an absent document.
WITH required(doc_type) AS (
    VALUES ('W9'), ('BUSINESS_LICENSE'), ('INSURANCE_COI'),
           ('SIGNED_DEALER_AGREEMENT'), ('BANK_LETTER')
)
SELECT
    p.partner_id                                      AS partner_id,
    'CTRL_DOC_MISSING'                                AS control_id,
    'High'                                            AS severity,
    '{"doc_type":"' || r.doc_type || '","file_state":"' ||
        COALESCE(d.file_state, 'absent') || '"}'       AS evidence_json
FROM partners p
CROSS JOIN required r
LEFT JOIN onboarding_docs d
       ON d.partner_id = p.partner_id
      AND d.doc_type = r.doc_type
WHERE d.doc_id IS NULL
   OR d.file_state = 'missing';
