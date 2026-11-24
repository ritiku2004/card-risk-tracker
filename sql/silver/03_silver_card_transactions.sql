-- =====================================================================
-- 03_silver_card_transactions.sql
-- Ingest, cleanse, deduplicate transactions and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- Partitioning & Clustering: Partitioned by DATE(txn_timestamp), clustered by customer_id, merchant_id
-- =====================================================================

-- Ensure batch idempotency for transactions in quarantine log
DELETE FROM card_silver.rejected_records WHERE batch_id = @batch_id AND source_table = 'card_transactions';

-- STEP 1: STORE REJECTED TRANSACTION ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_AMOUNT -> INVALID_TIMESTAMP -> UNKNOWN_CUSTOMER -> UNKNOWN_MERCHANT
INSERT INTO `card_silver.rejected_records` (
  source_table,
  record_key,
  reason,
  raw_record,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(txn_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.card_transactions`
    WHERE batch_id = @batch_id
),
parsed_fields AS (
  SELECT
    t.*,
    COALESCE(
      SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(t.txn_timestamp)),
      SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(t.txn_timestamp)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(t.txn_timestamp)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(t.txn_timestamp)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(t.txn_timestamp)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(t.txn_timestamp))
    ) AS parsed_txn_timestamp,
    SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
  FROM bronze_deduped t
)
SELECT 
  'card_transactions' AS source_table,
  NULLIF(TRIM(t.txn_id), '') AS record_key,
  CASE 
    WHEN t.txn_id IS NULL OR TRIM(t.txn_id) = '' THEN 'MISSING_ID'
    WHEN t.parsed_amount IS NULL OR t.parsed_amount <= 0 THEN 'INVALID_AMOUNT'
    WHEN t.parsed_txn_timestamp IS NULL THEN 'INVALID_TIMESTAMP'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
    WHEN m.merchant_id IS NULL THEN 'UNKNOWN_MERCHANT'
  END AS reason,
  TO_JSON_STRING(t) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_fields t
LEFT JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
LEFT JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
WHERE t.rn = 1
  AND (
    t.txn_id IS NULL 
    OR TRIM(t.txn_id) = ''
    OR t.parsed_amount IS NULL 
    OR t.parsed_amount <= 0
    OR t.parsed_txn_timestamp IS NULL
    OR c.customer_id IS NULL 
    OR m.merchant_id IS NULL
  );
