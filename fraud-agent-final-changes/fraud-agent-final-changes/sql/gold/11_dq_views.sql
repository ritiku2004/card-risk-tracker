-- =====================================================================
-- 11_dq_views.sql
-- Description: Analytical and operational reporting views on card_gold.dq_report
-- =====================================================================

-- ---------------------------------------------------------------------
-- VIEW 1: LATEST BATCH DQ HEALTH SCORECARD
-- Filters automatically to the most recently completed batch
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW `card_gold.v_dq_latest_batch` AS
SELECT 
  batch_id,
  entity_name,
  target_silver_table,
  rows_bronze,
  rows_silver,
  duplicates_removed,
  rows_rejected,
  discrepancy_count,
  conservation_status,
  acceptance_rate_pct,
  rejection_rate_pct,
  duplicate_rate_pct,
  primary_rejection_reason,
  rejection_reasons_summary,
  rows_used_in_gold,
  gold_alerts_triggered,
  load_timestamp
FROM `card_gold.dq_report`
WHERE batch_id = (
  SELECT batch_id 
  FROM `card_gold.dq_report` 
  ORDER BY load_timestamp DESC 
  LIMIT 1
)
ORDER BY entity_name;

-- ---------------------------------------------------------------------
-- VIEW 2: BATCH-OVER-BATCH QUALITY TRENDS
-- Evaluates drift and quality degradation across successive batches
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW `card_gold.v_dq_batch_trends` AS
WITH ranked_batches AS (
  SELECT 
    batch_id,
    entity_name,
    load_timestamp,
    acceptance_rate_pct,
    rejection_rate_pct,
    duplicate_rate_pct,
    rows_rejected,
    LAG(acceptance_rate_pct) OVER(PARTITION BY entity_name ORDER BY load_timestamp ASC) AS prev_acceptance_pct,
    LAG(rejection_rate_pct) OVER(PARTITION BY entity_name ORDER BY load_timestamp ASC) AS prev_rejection_pct
  FROM `card_gold.dq_report`
)
SELECT 
  batch_id,
  entity_name,
  load_timestamp,
  acceptance_rate_pct,
  ROUND(acceptance_rate_pct - prev_acceptance_pct, 2) AS acceptance_drift_pct,
  rejection_rate_pct,
  ROUND(rejection_rate_pct - prev_rejection_pct, 2) AS rejection_drift_pct,
  CASE 
    WHEN prev_rejection_pct IS NOT NULL AND (rejection_rate_pct - prev_rejection_pct) > 2.0 THEN 'ALERT_SPIKE'
    WHEN acceptance_rate_pct < 95.0 THEN 'LOW_ACCEPTANCE'
    ELSE 'HEALTHY'
  END AS quality_health_status
FROM ranked_batches
ORDER BY load_timestamp DESC, entity_name;
