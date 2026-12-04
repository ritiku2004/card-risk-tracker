-- =====================================================================
-- 06_rule_r2_two_cities.sql
-- Rule 2: Impossible travel / velocity detection view
-- Resolves city codes via card_silver.city_mapping & card_silver.city_code
-- Uses DATETIME_DIFF for local IST datetime calculation
-- =====================================================================

CREATE OR REPLACE VIEW card_gold.v_rule_r2_two_cities AS
WITH cfg AS (
  SELECT MAX(value) AS max_gap_minutes 
  FROM card_gold.rule_config 
  WHERE rule_id = 'R2' AND parameter = 'max_gap_minutes'
),
txns_with_city AS (
  SELECT 
    t.txn_id,
    t.customer_id,
    t.txn_timestamp,
    t.amount,
    t.channel,
    t.status,
    -- Ensure canonical city_code resolution
    COALESCE(cm.city_code, NULLIF(UPPER(TRIM(t.txn_city)), ''), 'UNKNOWN') AS txn_city
  FROM card_silver.card_transactions t
  LEFT JOIN card_silver.city_mapping cm 
    ON UPPER(TRIM(t.txn_city)) = cm.raw_city_alias
  LEFT JOIN card_silver.city_code cc 
    ON cm.city_code = cc.city_code
),
candidate_pairs AS (
  SELECT 
    t1.customer_id,
    'R2' AS rule_id,
    DATE(t2.txn_timestamp) AS alert_date,
    DATETIME_DIFF(t2.txn_timestamp, t1.txn_timestamp, MINUTE) AS observed_value,
    c.max_gap_minutes AS threshold_value,
    CONCAT(t1.txn_id, ', ', t2.txn_id) AS triggering_ids,
    ROW_NUMBER() OVER(PARTITION BY t1.customer_id, DATE(t2.txn_timestamp) ORDER BY t2.txn_timestamp ASC) AS rn
  FROM txns_with_city t1
  INNER JOIN txns_with_city t2 
    ON t1.customer_id = t2.customer_id
    AND t1.txn_id != t2.txn_id
    AND t1.txn_timestamp < t2.txn_timestamp
  CROSS JOIN cfg c
  WHERE t1.status = 'APPROVED' AND t2.status = 'APPROVED'
    AND t1.channel = 'IN_STORE' AND t2.channel = 'IN_STORE'
    AND t1.txn_city != t2.txn_city
    AND DATE(t2.txn_timestamp) BETWEEN '2026-09-01' AND '2026-09-30'
    AND DATETIME_DIFF(t2.txn_timestamp, t1.txn_timestamp, MINUTE) <= c.max_gap_minutes
)
SELECT 
  customer_id, rule_id, alert_date, observed_value, threshold_value, triggering_ids
FROM candidate_pairs
WHERE rn = 1;
