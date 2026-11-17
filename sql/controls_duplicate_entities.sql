-- CTRL_DUPLICATE_ENTITY: two partner records that share a tax id or whose
-- normalised legal names are identical (punctuation and spacing ignored).
SELECT
    a.partner_id                                      AS partner_id,
    'CTRL_DUPLICATE_ENTITY'                           AS control_id,
    'High'                                            AS severity,
    '{"duplicate_of":"' || b.partner_id || '","matched_on":"' ||
        CASE WHEN a.tax_id = b.tax_id
             THEN 'tax_id' ELSE 'normalized_name' END ||
        '","tax_id":"' || a.tax_id || '"}'            AS evidence_json
FROM partners a
JOIN partners b
  ON a.partner_id <> b.partner_id
WHERE a.tax_id = b.tax_id
   OR lower(replace(replace(replace(replace(replace(a.legal_name, '.', ''), ',', ''),
        '-', ''), ' ', ''), '&', 'and')) =
      lower(replace(replace(replace(replace(replace(b.legal_name, '.', ''), ',', ''),
        '-', ''), ' ', ''), '&', 'and'));
