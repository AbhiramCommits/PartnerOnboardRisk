-- CTRL_DORMANT_ACCESS: an active grant with no login in the last 90 days, or
-- an active grant that has never been used and is older than 90 days.
SELECT
    g.partner_id                                      AS partner_id,
    'CTRL_DORMANT_ACCESS'                             AS control_id,
    CASE WHEN g.last_login_date IS NULL THEN 'High' ELSE 'Medium' END AS severity,
    '{"grant_id":"' || g.grant_id || '","system":"' || g.system ||
        '","user_id":"' || g.user_id || '","last_login_date":"' ||
        COALESCE(g.last_login_date, 'never') || '","days_inactive":' ||
        COALESCE(CAST(julianday(:analysis_date) - julianday(g.last_login_date) AS INTEGER), 999) ||
        '}'                                           AS evidence_json
FROM access_grants g
WHERE g.revoked_date IS NULL
  AND (
        (g.last_login_date IS NULL AND g.granted_date < date(:analysis_date, '-90 day'))
        OR g.last_login_date < date(:analysis_date, '-90 day')
      );
