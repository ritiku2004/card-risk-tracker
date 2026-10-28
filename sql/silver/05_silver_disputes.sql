-- =====================================================================
-- 05_silver_disputes.sql
-- Ingest, cleanse, deduplicate disputes and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE REJECTED DISPUTE ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> UNKNOWN_CUSTOMER -> UNKNOWN_TRANSACTION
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
      PARTITION BY COALESCE(NULLIF(TRIM(dispute_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.disputes`
)
SELECT 
  'disputes' AS source_table,
  NULLIF(TRIM(d.dispute_id), '') AS record_key,
  CASE 
    WHEN d.dispute_id IS NULL OR TRIM(d.dispute_id) = '' THEN 'MISSING_ID'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
    WHEN t.txn_id IS NULL THEN 'UNKNOWN_TRANSACTION'
  END AS reason,
  TO_JSON_STRING(d) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM bronze_deduped d
LEFT JOIN `card_silver.customers` c ON TRIM(d.customer_id) = c.customer_id
LEFT JOIN `card_silver.card_transactions` t ON TRIM(d.txn_id) = t.txn_id
WHERE d.rn = 1
  AND (
    d.dispute_id IS NULL 
    OR TRIM(d.dispute_id) = ''
    OR c.customer_id IS NULL 
    OR t.txn_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER DISPUTES TABLE
CREATE OR REPLACE TABLE `card_silver.disputes` (
  dispute_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  txn_id STRING NOT NULL,
  dispute_date DATE NOT NULL,
  reason STRING NOT NULL,
  status STRING NOT NULL,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (dispute_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (txn_id) REFERENCES `card_silver.card_transactions`(txn_id) NOT ENFORCED
);

-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
INSERT INTO `card_silver.disputes` (
  dispute_id,
  customer_id,
  txn_id,
  dispute_date,
  reason,
  status,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(dispute_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.disputes`
)
SELECT
  TRIM(d.dispute_id) AS dispute_id,
  TRIM(d.customer_id) AS customer_id,
  TRIM(d.txn_id) AS txn_id,

  -- Multi-format date parsing with fallback
  COALESCE(
    SAFE.PARSE_DATE('%Y-%m-%d', TRIM(d.dispute_date)),
    SAFE.PARSE_DATE('%d/%m/%Y', TRIM(d.dispute_date)),
    SAFE.PARSE_DATE('%d-%b-%Y', TRIM(d.dispute_date)),
    CURRENT_DATE("Asia/Kolkata")
  ) AS dispute_date,

  -- Reason: Allowed values = NOT_ME, NOT_RECEIVED, or fallback
  COALESCE(UPPER(NULLIF(TRIM(d.reason), '')), 'NOT_ME') AS reason,

  -- Status: Allowed values = OPEN, CONFIRMED_FRAUD, REJECTED
  COALESCE(UPPER(NULLIF(TRIM(d.status), '')), 'OPEN') AS status,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM bronze_deduped d
JOIN `card_silver.customers` c ON TRIM(d.customer_id) = c.customer_id
JOIN `card_silver.card_transactions` t ON TRIM(d.txn_id) = t.txn_id
WHERE d.rn = 1
  AND d.dispute_id IS NOT NULL 
  AND TRIM(d.dispute_id) != '';
