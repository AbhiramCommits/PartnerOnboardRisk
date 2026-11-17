-- CTRL_DOC_EXPIRED: a document must be valid on the analysis date.
-- Severity escalates once a document has been expired for more than 90 days.
SELECT
    d.partner_id                                      AS partner_id,
    'CTRL_DOC_EXPIRED'                                AS control_id,
    CASE
        WHEN CAST(julianday(:analysis_date) - julianday(d.expiry_date) AS INTEGER) > 90
        THEN 'High' ELSE 'Medium'
    END                                               AS severity,
    '{"doc_type":"' || d.doc_type || '","expiry_date":"' || d.expiry_date ||
        '","days_expired":' ||
        CAST(julianday(:analysis_date) - julianday(d.expiry_date) AS INTEGER) ||
        '}'                                           AS evidence_json
FROM onboarding_docs d
WHERE d.expiry_date IS NOT NULL
  AND d.expiry_date < :analysis_date
  AND d.file_state <> 'missing';
