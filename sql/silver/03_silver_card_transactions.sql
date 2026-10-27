-- =====================================================================
-- STEP 1: STORE REJECTED TRANSACTION ROWS (BR-4)
-- Rejection Reasons: UNKNOWN_CUSTOMER, UNKNOWN_MERCHANT, INVALID_AMOUNT
-- =====================================================================
INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(txn_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.card_transactions`
)
SELECT 
  'card_transactions' AS source_table,
  t.txn_id AS record_key,
  CASE 
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
    WHEN m.merchant_id IS NULL THEN 'UNKNOWN_MERCHANT'
    WHEN SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
  END AS reason,
  TO_JSON_STRING(t) AS raw_record
FROM bronze_deduped t
LEFT JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
LEFT JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
WHERE t.rn = 1
  AND (
    c.customer_id IS NULL 
    OR m.merchant_id IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0
  );

-- =====================================================================
-- STEP 2: CREATE CLEAN SILVER TRANSACTIONS TABLE
-- =====================================================================
CREATE OR REPLACE TABLE `card_silver.card_transactions` (
  txn_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  txn_timestamp TIMESTAMP NOT NULL,
  amount NUMERIC NOT NULL,
  merchant_id STRING NOT NULL,
  channel STRING NOT NULL,
  txn_city STRING NOT NULL,
  status STRING NOT NULL,
  PRIMARY KEY (txn_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (merchant_id) REFERENCES `card_silver.merchants`(merchant_id) NOT ENFORCED
);

-- =====================================================================
-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
-- =====================================================================
INSERT INTO `card_silver.card_transactions` (
  txn_id,
  customer_id,
  txn_timestamp,
  amount,
  merchant_id,
  channel,
  txn_city,
  status
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(txn_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.card_transactions`
)
SELECT
  TRIM(t.txn_id) AS txn_id,
  TRIM(t.customer_id) AS customer_id,

  -- Multi-format timestamp parsing
  COALESCE(
    SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M:%S', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M', TRIM(t.txn_timestamp)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M:%S', TRIM(t.txn_timestamp))
  ) AS txn_timestamp,

  -- Numeric casting (strips ₹, commas)
  SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) AS amount,
  TRIM(t.merchant_id) AS merchant_id,

  -- Channel normalization: Allowed = IN_STORE, ONLINE
  CASE 
    WHEN UPPER(TRIM(t.channel)) IN ('ONLINE', 'ECOM') THEN 'ONLINE'
    WHEN UPPER(TRIM(t.channel)) IN ('IN_STORE', 'IN STORE', 'POS') THEN 'IN_STORE'
    ELSE UPPER(TRIM(t.channel))
  END AS channel,

  -- City normalization to the 6 allowed cities
  CASE 
    WHEN REGEXP_CONTAINS(UPPER(TRIM(t.txn_city)), r'\b(MUM|BOM|MUMBAI|BOMBAY)\b') THEN 'Mumbai'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(t.txn_city)), r'\b(DEL|DELHI|NEW\s*DELHI)\b') THEN 'Delhi'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(t.txn_city)), r'\b(BLR|BANG|BENGALURU|BANGALORE)\b') THEN 'Bengaluru'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(t.txn_city)), r'\b(CHE|MAA|CHENNAI|MADRAS)\b') THEN 'Chennai'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(t.txn_city)), r'\b(CCU|KOL|CAL|KOLKATA|CALCUTTA)\b') THEN 'Kolkata'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(t.txn_city)), r'\b(HYD|SEC|HYDERABAD|SECUNDERABAD)\b') THEN 'Hyderabad'
    ELSE INITCAP(TRIM(t.txn_city))
  END AS txn_city,

  -- Status: Allowed = APPROVED, DECLINED
  UPPER(TRIM(t.status)) AS status

FROM bronze_deduped t
JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
WHERE t.rn = 1
  AND SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) > 0; 