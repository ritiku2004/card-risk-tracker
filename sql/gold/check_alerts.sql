-- =====================================================================
-- 10_alert_reconciliation.sql
-- Audit query: verify exactly 12 alerts (3 per rule)
-- =====================================================================

SELECT 
  rule_id, 
  COUNT(*) AS alert_count,
  CASE WHEN COUNT(*) = 3 THEN 'PASS' ELSE 'FAIL' END AS status
FROM card_gold.alerts
GROUP BY rule_id
ORDER BY rule_id;