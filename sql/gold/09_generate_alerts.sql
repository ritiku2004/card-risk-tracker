-- =====================================================================
-- 09_generate_alerts.sql
-- Consolidate candidate streams into card_gold.alerts (Incremental Append)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

INSERT INTO `card_gold.alerts` (
  alert_id,
  customer_id,
  rule_id,
  alert_date,
  observed_value,
  threshold_value,
  triggering_ids,
  status,
  batch_id,
  load_timestamp
)
WITH max_existing AS (
  SELECT COALESCE(MAX(SAFE_CAST(SPLIT(alert_id, '-')[SAFE_OFFSET(2)] AS INT64)), 0) AS max_id
  FROM `card_gold.alerts`
  WHERE alert_id LIKE 'ALT-202609-%'
),
all_candidates AS (
  SELECT * FROM card_gold.v_rule_r1_spend_spike
  UNION ALL
  SELECT * FROM card_gold.v_rule_r2_two_cities
  UNION ALL
  SELECT * FROM card_gold.v_rule_r3_repeat_disputes
  UNION ALL
  SELECT * FROM card_gold.v_rule_r4_overpayment
),
first_alerts AS (
  -- At most 1 alert per customer per rule, on the earliest date it fires
  SELECT *,
    ROW_NUMBER() OVER(PARTITION BY customer_id, rule_id ORDER BY alert_date ASC) AS rn
  FROM all_candidates
),
filtered_new AS (
  SELECT 
    f.customer_id, f.rule_id, f.alert_date, f.observed_value, f.threshold_value, f.triggering_ids
  FROM first_alerts f
  LEFT JOIN `card_gold.alerts` existing
    ON f.customer_id = existing.customer_id 
   AND f.rule_id = existing.rule_id 
   AND f.alert_date = existing.alert_date
  WHERE f.rn = 1 AND existing.alert_id IS NULL
)
SELECT 
  CONCAT('ALT-202609-', LPAD(CAST(m.max_id + ROW_NUMBER() OVER(ORDER BY f.alert_date ASC, f.customer_id ASC, f.rule_id ASC) AS STRING), 3, '0')) AS alert_id,
  f.customer_id,
  f.rule_id,
  f.alert_date,
  CAST(f.observed_value AS NUMERIC) AS observed_value,
  CAST(f.threshold_value AS NUMERIC) AS threshold_value,
  f.triggering_ids,
  'OPEN' AS status,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM filtered_new f
CROSS JOIN max_existing m
ORDER BY alert_id;
