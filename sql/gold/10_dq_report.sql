-- =====================================================================
-- 10_dq_report.sql
-- Description: End-to-End Data Quality & Pipeline Lineage Mart (BR-4)
-- Guarantees: 100% Mathematical row conservation:
--   rows_bronze = rows_silver + duplicates_removed + rows_rejected
-- Works seamlessly whether querying by specific @batch_id or latest data
-- Replaced scalar CROSS JOIN pattern with unified entity dimensional joins
-- =====================================================================

-- Create table if it doesn't already exist to preserve historical audit runs
CREATE TABLE IF NOT EXISTS `card_gold.dq_report` (
  batch_id STRING NOT NULL OPTIONS(description = 'Unified Batch identifier (e.g. B_YYMMDD_HHMM)'),
  entity_name STRING NOT NULL OPTIONS(description = 'Source entity table analyzed for row conservation'),
  target_silver_table STRING NOT NULL OPTIONS(description = 'Fully qualified target silver table name'),
  downstream_gold_marts STRING NOT NULL OPTIONS(description = 'Downstream gold marts and analytical models consuming this entity'),
  rows_bronze INT64 NOT NULL OPTIONS(description = 'Total count of raw records ingested into card_bronze'),
  rows_silver INT64 NOT NULL OPTIONS(description = 'Clean, valid records accepted into card_silver'),
  duplicates_removed INT64 NOT NULL OPTIONS(description = 'Exact duplicate rows pruned during Silver deduplication window'),
  rows_rejected INT64 NOT NULL OPTIONS(description = 'Invalid, corrupt, or unlinked records quarantined in rejected_records'),
  discrepancy_count INT64 NOT NULL OPTIONS(description = 'Leakage count: rows_bronze - (rows_silver + duplicates_removed + rows_rejected). Exactly 0 when balanced.'),
  conservation_status STRING NOT NULL OPTIONS(description = 'Conservation audit status (BALANCED if discrepancy_count = 0, else DISCREPANCY_DETECTED)'),
  acceptance_rate_pct NUMERIC NOT NULL OPTIONS(description = 'Percentage of bronze records promoted to silver: ROUND((rows_silver / rows_bronze) * 100, 2)'),
  rejection_rate_pct NUMERIC NOT NULL OPTIONS(description = 'Percentage of bronze records quarantined: ROUND((rows_rejected / rows_bronze) * 100, 2)'),
  duplicate_rate_pct NUMERIC NOT NULL OPTIONS(description = 'Percentage of bronze records dropped as duplicates: ROUND((duplicates_removed / rows_bronze) * 100, 2)'),
  primary_rejection_reason STRING OPTIONS(description = 'Most frequent rejection reason code for this entity'),
  rejection_reasons_summary STRING OPTIONS(description = 'Formatted summary of all rejection reasons and their counts'),
  rows_used_in_gold INT64 NOT NULL OPTIONS(description = 'Count of distinct entity records actively feeding gold marts'),
  gold_alerts_triggered INT64 NOT NULL OPTIONS(description = 'Count of risk/AML alerts generated from this entity'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when reconciliation was executed'),
  PRIMARY KEY (batch_id, entity_name) NOT ENFORCED
)
PARTITION BY DATE(load_timestamp)
CLUSTER BY batch_id, entity_name
OPTIONS (
  description = 'Data Quality and Pipeline Lineage report verifying 100% row conservation from Bronze to Silver to Gold'
);

-- Delete existing audit for this specific batch for idempotency
DELETE FROM `card_gold.dq_report` 
WHERE batch_id = COALESCE(
  (SELECT batch_id FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id LIMIT 1),
  (SELECT batch_id FROM `card_bronze.card_transactions` ORDER BY load_timestamp DESC LIMIT 1),
  @batch_id
);

INSERT INTO `card_gold.dq_report` (
  batch_id,
  entity_name,
  target_silver_table,
  downstream_gold_marts,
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
)
WITH
-- Resolve target batch to audit: Use @batch_id if matching records exist, otherwise pick latest available batch in bronze
target_batch AS (
  SELECT 
    COALESCE(
      (SELECT batch_id FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id LIMIT 1),
      (SELECT batch_id FROM `card_bronze.card_transactions` ORDER BY load_timestamp DESC LIMIT 1),
      @batch_id
    ) AS active_batch_id
),

-- Entity Master Dimension for reporting
entities AS (
  SELECT 'customers' AS entity_name, 'card_silver.customers' AS target_silver_table, 'customer_profile, monthly_card_summary, alerts' AS downstream_gold_marts UNION ALL
  SELECT 'merchants', 'card_silver.merchants', 'merchant_fraud_links' UNION ALL
  SELECT 'card_transactions', 'card_silver.card_transactions', 'monthly_card_summary, merchant_fraud_links, alerts (R1, R2)' UNION ALL
  SELECT 'card_repayments', 'card_silver.card_repayments', 'monthly_card_summary, alerts (R4)' UNION ALL
  SELECT 'disputes', 'card_silver.disputes', 'merchant_fraud_links, alerts (R3)' UNION ALL
  SELECT 'account_events', 'card_silver.account_events', 'customer_profile' UNION ALL
  SELECT 'notes_raw', 'card_silver.notes', 'support_audit_mart' UNION ALL
  SELECT 'cards', 'card_silver.cards', 'customer_card_mart' UNION ALL
  SELECT 'customer_contact', 'card_silver.customer_contact', 'customer_profile_context' UNION ALL
),

-- Bronze rows and duplicates per entity
bronze_metrics AS (
  SELECT 'customers' AS entity_name, COUNT(*) AS total_rows, COUNTIF(rn > 1) AS dup_rows
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.customers` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'merchants', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(merchant_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.merchants` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'card_transactions', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(txn_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.card_transactions` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'card_repayments', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(repayment_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.card_repayments` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'disputes', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(dispute_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.disputes` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'account_events', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(event_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.account_events` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'notes_raw', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.notes_raw` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'cards', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(card_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.cards` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
  UNION ALL
  SELECT 'customer_contact', COUNT(*), COUNTIF(rn > 1)
  FROM (
    SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
    FROM `card_bronze.customer_contact` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
  )
),

-- Silver row counts per entity
silver_metrics AS (
  SELECT 'customers' AS entity_name, COUNT(*) AS cnt FROM `card_silver.customers` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'merchants', COUNT(*) FROM `card_silver.merchants` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'card_transactions', COUNT(*) FROM `card_silver.card_transactions` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'card_repayments', COUNT(*) FROM `card_silver.card_repayments` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'disputes', COUNT(*) FROM `card_silver.disputes` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'account_events', COUNT(*) FROM `card_silver.account_events` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'notes_raw', COUNT(*) FROM `card_silver.notes` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'cards', COUNT(*) FROM `card_silver.cards` WHERE batch_id = (SELECT active_batch_id FROM target_batch) UNION ALL
  SELECT 'customer_contact', COUNT(*) FROM `card_silver.customer_contact` WHERE batch_id = (SELECT active_batch_id FROM target_batch)
),

-- Rejection counts and formatted reason summary per entity
rejections_grouped AS (
  SELECT 
    source_table AS entity_name,
    SUM(cnt) AS total_rejected,
    ARRAY_AGG(STRUCT(reason, cnt) ORDER BY cnt DESC)[SAFE_OFFSET(0)].reason AS primary_reason,
    STRING_AGG(CONCAT(reason, ': ', CAST(cnt AS STRING)), ', ' ORDER BY cnt DESC) AS summary
  FROM (
    SELECT source_table, reason, COUNT(*) AS cnt
    FROM `card_silver.rejected_records`
    WHERE batch_id = (SELECT active_batch_id FROM target_batch)
    GROUP BY source_table, reason
  )
  GROUP BY source_table
),

-- Gold downstream consumption and alert metrics
gold_metrics AS (
  SELECT 
    'customers' AS entity_name,
    (SELECT COUNT(DISTINCT customer_id) FROM `card_gold.customer_profile` WHERE batch_id = (SELECT active_batch_id FROM target_batch)) AS used_in_gold,
    (SELECT COUNT(*) FROM `card_gold.alerts` WHERE batch_id = (SELECT active_batch_id FROM target_batch)) AS alerts_count
  UNION ALL
  SELECT 
    'merchants',
    (SELECT COUNT(DISTINCT merchant_id) FROM `card_gold.merchant_fraud_links` WHERE batch_id = (SELECT active_batch_id FROM target_batch)),
    0
  UNION ALL
  SELECT 
    'card_transactions',
    (SELECT COUNT(DISTINCT t.txn_id) FROM `card_silver.card_transactions` t INNER JOIN `card_gold.monthly_card_summary` s ON t.customer_id = s.customer_id WHERE t.batch_id = (SELECT active_batch_id FROM target_batch)),
    (SELECT COUNT(*) FROM `card_gold.alerts` WHERE rule_id IN ('R1', 'R2') AND batch_id = (SELECT active_batch_id FROM target_batch))
  UNION ALL
  SELECT 
    'card_repayments',
    (SELECT COUNT(DISTINCT r.repayment_id) FROM `card_silver.card_repayments` r INNER JOIN `card_gold.monthly_card_summary` s ON r.customer_id = s.customer_id WHERE r.batch_id = (SELECT active_batch_id FROM target_batch)),
    (SELECT COUNT(*) FROM `card_gold.alerts` WHERE rule_id = 'R4' AND batch_id = (SELECT active_batch_id FROM target_batch))
  UNION ALL
  SELECT 
    'disputes',
    (SELECT COUNT(DISTINCT d.dispute_id) FROM `card_silver.disputes` d INNER JOIN `card_gold.merchant_fraud_links` m ON TRUE WHERE d.batch_id = (SELECT active_batch_id FROM target_batch)),
    (SELECT COUNT(*) FROM `card_gold.alerts` WHERE rule_id = 'R3' AND batch_id = (SELECT active_batch_id FROM target_batch))
  UNION ALL
  SELECT 
    'account_events',
    (SELECT COUNT(DISTINCT customer_id) FROM `card_silver.account_events` WHERE batch_id = (SELECT active_batch_id FROM target_batch)),
    0
  UNION ALL
  SELECT 
    'notes_raw',
    (SELECT COUNT(*) FROM `card_silver.notes` WHERE batch_id = (SELECT active_batch_id FROM target_batch)),
    0
  UNION ALL
  SELECT
    'cards',
    (SELECT COUNT(DISTINCT card_id) FROM `card_silver.cards` WHERE batch_id = (SELECT active_batch_id FROM target_batch)),
    0
  UNION ALL
  SELECT
    'customer_contact',
    (SELECT COUNT(DISTINCT customer_id) FROM `card_silver.customer_contact` WHERE batch_id = (SELECT active_batch_id FROM target_batch)),
    0
)

SELECT 
  (SELECT active_batch_id FROM target_batch) AS batch_id,
  e.entity_name,
  e.target_silver_table,
  e.downstream_gold_marts,
  COALESCE(b.total_rows, 0) AS rows_bronze,
  COALESCE(s.cnt, 0) AS rows_silver,
  COALESCE(b.dup_rows, 0) AS duplicates_removed,
  COALESCE(r.total_rejected, 0) AS rows_rejected,
  (COALESCE(b.total_rows, 0) - (COALESCE(s.cnt, 0) + COALESCE(b.dup_rows, 0) + COALESCE(r.total_rejected, 0))) AS discrepancy_count,
  CASE 
    WHEN COALESCE(b.total_rows, 0) = (COALESCE(s.cnt, 0) + COALESCE(b.dup_rows, 0) + COALESCE(r.total_rejected, 0)) THEN 'BALANCED'
    ELSE 'DISCREPANCY_DETECTED'
  END AS conservation_status,
  ROUND(CAST(COALESCE(SAFE_DIVIDE(s.cnt, b.total_rows) * 100, 0) AS NUMERIC), 2) AS acceptance_rate_pct,
  ROUND(CAST(COALESCE(SAFE_DIVIDE(r.total_rejected, b.total_rows) * 100, 0) AS NUMERIC), 2) AS rejection_rate_pct,
  ROUND(CAST(COALESCE(SAFE_DIVIDE(b.dup_rows, b.total_rows) * 100, 0) AS NUMERIC), 2) AS duplicate_rate_pct,
  r.primary_reason AS primary_rejection_reason,
  r.summary AS rejection_reasons_summary,
  COALESCE(g.used_in_gold, 0) AS rows_used_in_gold,
  COALESCE(g.alerts_count, 0) AS gold_alerts_triggered,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM entities e
LEFT JOIN bronze_metrics b ON e.entity_name = b.entity_name
LEFT JOIN silver_metrics s ON e.entity_name = s.entity_name
LEFT JOIN rejections_grouped r ON e.entity_name = r.entity_name
LEFT JOIN gold_metrics g ON e.entity_name = g.entity_name
ORDER BY e.entity_name;
