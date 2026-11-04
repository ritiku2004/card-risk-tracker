-- =====================================================================
-- 07_rule_r3_repeat_disputes.sql
-- Rule 3: Repeat disputes detection view
-- Dynamic observed_value and full aggregation of triggering dispute IDs
-- =====================================================================

CREATE OR REPLACE VIEW card_gold.v_rule_r3_repeat_disputes AS
WITH cfg AS (
  SELECT 
    MAX(CASE WHEN parameter = 'min_disputes' THEN value END) AS min_disputes,
    MAX(CASE WHEN parameter = 'window_days' THEN value END) AS window_days
  FROM card_gold.rule_config
  WHERE rule_id = 'R3'
),
disputes_in_window AS (
  SELECT 
    d2.customer_id,
    'R3' AS rule_id,
    d2.dispute_date AS alert_date,
    COUNT(DISTINCT d1.dispute_id) AS observed_value,
    c.min_disputes AS threshold_value,
    STRING_AGG(DISTINCT d1.dispute_id, ', ' ORDER BY d1.dispute_id) AS triggering_ids,
    ROW_NUMBER() OVER(PARTITION BY d2.customer_id ORDER BY d2.dispute_date ASC, d2.dispute_id ASC) AS rn
  FROM card_silver.disputes d2
  JOIN card_silver.disputes d1
    ON d2.customer_id = d1.customer_id
    AND d1.dispute_date <= d2.dispute_date
    AND DATE_DIFF(d2.dispute_date, d1.dispute_date, DAY) <= (SELECT window_days FROM cfg)
  CROSS JOIN cfg c
  WHERE d2.dispute_date BETWEEN '2026-09-01' AND '2026-09-30'
  GROUP BY d2.customer_id, d2.dispute_date, d2.dispute_id, c.min_disputes
  HAVING COUNT(DISTINCT d1.dispute_id) >= c.min_disputes
)
SELECT 
  customer_id, rule_id, alert_date, observed_value, threshold_value, triggering_ids
FROM disputes_in_window
WHERE rn = 1;
