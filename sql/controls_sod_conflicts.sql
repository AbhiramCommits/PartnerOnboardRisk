-- CTRL_SOD_CONFLICT: segregation-of-duties violations in two forms:
--   1. one user both created and approved the same order;
--   2. one active user holds an order-entry role and an invoice-approval role.
SELECT DISTINCT
    o.partner_id                                      AS partner_id,
    'CTRL_SOD_CONFLICT'                               AS control_id,
    'High'                                            AS severity,
    '{"rule":"same_user_create_approve","order_id":"' || o.order_id ||
        '","user_id":"' || o.created_by_user || '"}'  AS evidence_json
FROM orders o
WHERE o.created_by_user = o.approved_by_user

UNION ALL

SELECT DISTINCT
    a.partner_id                                      AS partner_id,
    'CTRL_SOD_CONFLICT'                               AS control_id,
    'High'                                            AS severity,
    '{"rule":"conflicting_roles","user_id":"' || a.user_id ||
        '","roles":["' || a.system || ':' || a.role || '","' ||
        b.system || ':' || b.role || '"]}'            AS evidence_json
FROM access_grants a
JOIN access_grants b
  ON a.user_id = b.user_id
 AND a.partner_id = b.partner_id
 AND a.system = 'ORDER_PORTAL'
 AND b.system = 'INVOICE_HUB'
WHERE a.revoked_date IS NULL
  AND b.revoked_date IS NULL
  AND a.role IN ('order_creator', 'sales_rep')
  AND b.role IN ('invoice_approver', 'collections_manager');
