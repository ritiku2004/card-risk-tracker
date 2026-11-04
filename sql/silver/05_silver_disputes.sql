-- =====================================================================
-- 05_silver_disputes.sql
-- Ingest, cleanse, deduplicate disputes and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- Ensure batch idempotency for disputes in quarantine log
DELETE FROM card_silver.rejected_records WHERE batch_id = @batch_id AND source_table = 'disputes';

-- STEP 1: STORE REJECTED DISPUTE ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_DATE -> UNKNOWN_CUSTOMER -> UNKNOWN_TRANSACTION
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
    WHERE batch_id = @batch_id
),
parsed_dates AS (
  SELECT
    d.*,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(d.dispute_date)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(d.dispute_date)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(d.dispute_date))
    ) AS parsed_dispute_date
  FROM bronze_deduped d
)
SELECT 
  'disputes' AS source_table,
  NULLIF(TRIM(d.dispute_id), '') AS record_key,
  CASE 
    WHEN d.dispute_id IS NULL OR TRIM(d.dispute_id) = '' THEN 'MISSING_ID'
    WHEN d.parsed_dispute_date IS NULL THEN 'INVALID_DATE'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
    WHEN t.txn_id IS NULL THEN 'UNKNOWN_TRANSACTION'
  END AS reason,
  TO_JSON_STRING(d) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_dates d
LEFT JOIN `card_silver.customers` c ON TRIM(d.customer_id) = c.customer_id
LEFT JOIN `card_silver.card_transactions` t ON TRIM(d.txn_id) = t.txn_id
WHERE d.rn = 1
  AND (
    d.dispute_id IS NULL 
    OR TRIM(d.dispute_id) = ''
    OR d.parsed_dispute_date IS NULL
    OR c.customer_id IS NULL 
    OR t.txn_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER DISPUTES TABLE
CREATE TABLE IF NOT EXISTS `card_silver.disputes` (
  dispute_id STRING NOT NULL OPTIONS(description = 'Unique dispute ticket identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Cardholder customer identifier lodging dispute, foreign key to customers'),
  txn_id STRING NOT NULL OPTIONS(description = 'Disputed transaction identifier, foreign key to card_transactions'),
  dispute_date DATE NOT NULL OPTIONS(description = 'Calendar date dispute was formally lodged'),
  reason STRING NOT NULL OPTIONS(description = 'Dispute reason category (e.g. NOT_ME, NOT_RECEIVED)'),
  status STRING NOT NULL OPTIONS(description = 'Dispute investigation resolution (e.g. OPEN, CONFIRMED_FRAUD, REJECTED)'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when cleaned in Silver'),
  PRIMARY KEY (dispute_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (txn_id) REFERENCES `card_silver.card_transactions`(txn_id) NOT ENFORCED
)
OPTIONS (
  description = 'Clean, deduplicated, and validated customer fraud disputes linked to verified customers and transactions'
);

-- Ensure batch idempotency in silver disputes
DELETE FROM `card_silver.disputes` WHERE batch_id = @batch_id;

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
    WHERE batch_id = @batch_id
),
parsed_dates AS (
  SELECT
    d.*,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(d.dispute_date)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(d.dispute_date)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(d.dispute_date))
    ) AS parsed_dispute_date
  FROM bronze_deduped d
)
SELECT
  TRIM(d.dispute_id) AS dispute_id,
  TRIM(d.customer_id) AS customer_id,
  TRIM(d.txn_id) AS txn_id,
  d.parsed_dispute_date AS dispute_date,

  -- Reason: Allowed values = NOT_ME, NOT_RECEIVED
  COALESCE(UPPER(NULLIF(TRIM(d.reason), '')), 'NOT_ME') AS reason,

  -- Status: Allowed values = OPEN, CONFIRMED_FRAUD, REJECTED
  COALESCE(UPPER(NULLIF(TRIM(d.status), '')), 'OPEN') AS status,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM parsed_dates d
JOIN `card_silver.customers` c ON TRIM(d.customer_id) = c.customer_id
JOIN `card_silver.card_transactions` t ON TRIM(d.txn_id) = t.txn_id
WHERE d.rn = 1
  AND d.dispute_id IS NOT NULL 
  AND TRIM(d.dispute_id) != ''
  AND d.parsed_dispute_date IS NOT NULL
  AND c.customer_id IS NOT NULL 
  AND t.txn_id IS NOT NULL;
