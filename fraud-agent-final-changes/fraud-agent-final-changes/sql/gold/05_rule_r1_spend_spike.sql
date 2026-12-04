-- =====================================================================
-- 05_rule_r1_spend_spike.sql
-- Rule 1: Spend spike detection view
-- Threshold value: GREATEST(min_day_spend, spend_multiple * avg_daily_spend)
-- =====================================================================

CREATE OR REPLACE VIEW card_gold.v_rule_r1_spend_spike AS
WITH cfg AS (
  SELECT 
    MAX(CASE WHEN parameter = 'min_day_spend' THEN value END) AS min_day_spend,
    MAX(CASE WHEN parameter = 'spend_multiple' THEN value END) AS spend_multiple
  FROM card_gold.rule_config
  WHERE rule_id = 'R1'
),
daily_spend AS (
  SELECT 
    t.customer_id,
    DATE(t.txn_timestamp) AS alert_date,
    SUM(t.amount) AS day_spend,
    STRING_AGG(t.txn_id, ', ' ORDER BY t.txn_timestamp) AS triggering_ids
  FROM card_silver.card_transactions t
  WHERE t.status = 'APPROVED'
    AND DATE(t.txn_timestamp) BETWEEN '2026-09-01' AND '2026-09-30'
  GROUP BY t.customer_id, alert_date
)
SELECT 
  d.customer_id,
  'R1' AS rule_id,
  d.alert_date,
  d.day_spend AS observed_value,
  GREATEST(c.min_day_spend, c.spend_multiple * cp.avg_daily_spend) AS threshold_value,
  d.triggering_ids
FROM daily_spend d
INNER JOIN card_gold.customer_profile cp ON d.customer_id = cp.customer_id
CROSS JOIN cfg c
WHERE d.day_spend >= c.min_day_spend
  AND d.day_spend >= (c.spend_multiple * cp.avg_daily_spend);
