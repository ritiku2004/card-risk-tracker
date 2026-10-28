-- =====================================================================
-- 03_silver_card_transactions.sql
-- Ingest, cleanse, deduplicate transactions and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE REJECTED TRANSACTION ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_AMOUNT -> UNKNOWN_CUSTOMER -> UNKNOWN_MERCHANT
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
)
SELECT 
  'card_transactions' AS source_table,
  NULLIF(TRIM(t.txn_id), '') AS record_key,
  CASE 
    WHEN t.txn_id IS NULL OR TRIM(t.txn_id) = '' THEN 'MISSING_ID'
    WHEN SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
    WHEN m.merchant_id IS NULL THEN 'UNKNOWN_MERCHANT'
  END AS reason,
  TO_JSON_STRING(t) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM bronze_deduped t
LEFT JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
LEFT JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
WHERE t.rn = 1
  AND (
    t.txn_id IS NULL 
    OR TRIM(t.txn_id) = ''
    OR SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0
    OR c.customer_id IS NULL 
    OR m.merchant_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER TRANSACTIONS TABLE
CREATE OR REPLACE TABLE `card_silver.card_transactions` (
  txn_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  txn_timestamp TIMESTAMP NOT NULL,
  amount NUMERIC NOT NULL,
  merchant_id STRING NOT NULL,
  channel STRING NOT NULL,
  txn_city STRING NOT NULL,
  status STRING NOT NULL,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (txn_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (merchant_id) REFERENCES `card_silver.merchants`(merchant_id) NOT ENFORCED
);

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
)
SELECT
  TRIM(t.txn_id) AS txn_id,
  TRIM(t.customer_id) AS customer_id,

  -- Multi-format timestamp parsing with fallback
  COALESCE(
    SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M:%S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M:%S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M', TRIM(t.txn_timestamp)),
    TIMESTAMP(DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata"), "Asia/Kolkata")
  ) AS txn_timestamp,

  -- Numeric casting (strips currency symbols and commas)
  SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) AS amount,
  TRIM(t.merchant_id) AS merchant_id,

  -- Channel normalization: ONLINE, IN_STORE, or UNKNOWN
  CASE 
    WHEN UPPER(TRIM(t.channel)) IN ('ONLINE', 'ECOM', 'WEB', 'APP') THEN 'ONLINE'
    WHEN UPPER(TRIM(t.channel)) IN ('IN_STORE', 'IN STORE', 'POS', 'SWIPE') THEN 'IN_STORE'
    ELSE 'UNKNOWN'
  END AS channel,

  -- Resolve city via city_mapping -> city_code
  COALESCE(cc.canonical_city, INITCAP(NULLIF(TRIM(t.txn_city), '')), 'Unknown') AS txn_city,

  -- Status: Allowed = APPROVED, DECLINED
  CASE 
    WHEN UPPER(TRIM(t.status)) IN ('DECLINED', 'FAILED', 'REJECTED') THEN 'DECLINED'
    ELSE 'APPROVED'
  END AS status,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM bronze_deduped t
JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
LEFT JOIN `card_silver.city_mapping` cm 
  ON UPPER(TRIM(t.txn_city)) = cm.raw_city_alias
LEFT JOIN `card_silver.city_code` cc 
  ON cm.city_code = cc.city_code
WHERE t.rn = 1
  AND t.txn_id IS NOT NULL 
  AND TRIM(t.txn_id) != ''
  AND SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) > 0;
