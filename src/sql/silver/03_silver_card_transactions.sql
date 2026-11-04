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

-- STEP 2: CREATE CLEAN SILVER TRANSACTIONS TABLE
CREATE TABLE IF NOT EXISTS `card_silver.card_transactions` (
  txn_id STRING NOT NULL OPTIONS(description = 'Unique transaction identifier from payment network'),
  customer_id STRING NOT NULL OPTIONS(description = 'Cardholder customer identifier, foreign key to customers'),
  txn_timestamp DATETIME NOT NULL OPTIONS(description = 'Local transaction authorization datetime in Indian Standard Time (Asia/Kolkata)'),
  amount NUMERIC NOT NULL OPTIONS(description = 'Transaction currency amount in INR (strictly positive)'),
  merchant_id STRING NOT NULL OPTIONS(description = 'Merchant identifier where payment occurred, foreign key to merchants'),
  channel STRING NOT NULL OPTIONS(description = 'Transaction channel normalized to ONLINE or IN_STORE'),
  txn_city STRING NOT NULL OPTIONS(description = 'Standardized 3-letter city code where swipe occurred, foreign key to city_code'),
  status STRING NOT NULL OPTIONS(description = 'Authorization outcome normalized to APPROVED or DECLINED'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when cleaned in Silver'),
  PRIMARY KEY (txn_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (merchant_id) REFERENCES `card_silver.merchants`(merchant_id) NOT ENFORCED,
  FOREIGN KEY (txn_city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
PARTITION BY DATE(txn_timestamp)
CLUSTER BY customer_id, merchant_id
OPTIONS (
  description = 'Clean, deduplicated, and validated credit card transaction logs with standardized city codes and local IST datetimes'
);

-- Ensure batch idempotency in silver transactions
DELETE FROM `card_silver.card_transactions` WHERE batch_id = @batch_id;

-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
INSERT INTO `card_silver.card_transactions` (
  txn_id,
  customer_id,
  txn_timestamp,
  amount,
  merchant_id,
  channel,
  txn_city,
  status,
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
  TRIM(t.txn_id) AS txn_id,
  TRIM(t.customer_id) AS customer_id,
  t.parsed_txn_timestamp AS txn_timestamp,
  t.parsed_amount AS amount,
  TRIM(t.merchant_id) AS merchant_id,

  -- Channel normalization: ONLINE, IN_STORE, or UNKNOWN
  CASE 
    WHEN UPPER(TRIM(t.channel)) IN ('ONLINE', 'ECOM', 'WEB', 'APP') THEN 'ONLINE'
    WHEN UPPER(TRIM(t.channel)) IN ('IN_STORE', 'IN STORE', 'POS', 'SWIPE') THEN 'IN_STORE'
    ELSE 'UNKNOWN'
  END AS channel,

  -- Resolve standardized city_code via city_mapping -> city_code
  COALESCE(cm.city_code, NULLIF(UPPER(TRIM(t.txn_city)), ''), 'UNKNOWN') AS txn_city,

  -- Status: Allowed = APPROVED, DECLINED
  CASE 
    WHEN UPPER(TRIM(t.status)) IN ('DECLINED', 'FAILED', 'REJECTED') THEN 'DECLINED'
    ELSE 'APPROVED'
  END AS status,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM parsed_fields t
JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
LEFT JOIN `card_silver.city_mapping` cm 
  ON UPPER(TRIM(t.txn_city)) = cm.raw_city_alias
LEFT JOIN `card_silver.city_code` cc 
  ON cm.city_code = cc.city_code
WHERE t.rn = 1
  AND t.txn_id IS NOT NULL 
  AND TRIM(t.txn_id) != ''
  AND t.parsed_amount > 0
  AND t.parsed_txn_timestamp IS NOT NULL
  AND c.customer_id IS NOT NULL 
  AND m.merchant_id IS NOT NULL;
