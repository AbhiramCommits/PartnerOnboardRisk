-- CTRL_COLLECTIONS_RISK: unpaid invoices more than 60 days past due, grouped
-- by partner. Severity rises with the concentration of overdue balance.
SELECT
    i.partner_id                                      AS partner_id,
    'CTRL_COLLECTIONS_RISK'                           AS control_id,
    CASE
        WHEN SUM(i.amount) >= 100000 THEN 'Critical'
        WHEN SUM(i.amount) >= 50000  THEN 'High'
        ELSE 'Medium'
    END                                               AS severity,
    '{"overdue_invoices":' || COUNT(*) ||
        ',"overdue_amount":' || ROUND(SUM(i.amount), 2) ||
        ',"max_days_past_due":' || MAX(i.days_past_due) || '}' AS evidence_json
FROM invoices i
WHERE i.paid_date IS NULL
  AND i.days_past_due > 60
GROUP BY i.partner_id;
