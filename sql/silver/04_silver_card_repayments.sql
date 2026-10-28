-- =====================================================================
-- 04_silver_card_repayments.sql
-- Ingest, cleanse, deduplicate repayments and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE REJECTED REPAYMENT ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_AMOUNT -> UNKNOWN_CUSTOMER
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
      PARTITION BY COALESCE(NULLIF(TRIM(repayment_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.card_repayments`
)
SELECT 
  'card_repayments' AS source_table,
  NULLIF(TRIM(r.repayment_id), '') AS record_key,
  CASE 
    WHEN r.repayment_id IS NULL OR TRIM(r.repayment_id) = '' THEN 'MISSING_ID'
    WHEN SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
  END AS reason,
  TO_JSON_STRING(r) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM bronze_deduped r
LEFT JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
WHERE r.rn = 1
  AND (
    r.repayment_id IS NULL 
    OR TRIM(r.repayment_id) = ''
    OR SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0
    OR c.customer_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER REPAYMENTS TABLE
CREATE OR REPLACE TABLE `card_silver.card_repayments` (
  repayment_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  paid_at TIMESTAMP NOT NULL,
  amount NUMERIC NOT NULL,
  method STRING NOT NULL,
  payer_name STRING NOT NULL,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (repayment_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
);

-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
INSERT INTO `card_silver.card_repayments` (
  repayment_id,
  customer_id,
  paid_at,
  amount,
  method,
  payer_name,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(repayment_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.card_repayments`
)
SELECT
  TRIM(r.repayment_id) AS repayment_id,
  TRIM(r.customer_id) AS customer_id,

  -- Multi-format timestamp parsing with fallback
  COALESCE(
    SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M:%S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M:%S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M', TRIM(r.paid_at)),
    TIMESTAMP(DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata"), "Asia/Kolkata")
  ) AS paid_at,

  -- Numeric casting (strips currency symbols and commas)
  SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) AS amount,

  -- Method: Allowed values strictly CASH or TRANSFER
  CASE 
    WHEN UPPER(TRIM(r.method)) = 'CASH' THEN 'CASH'
    ELSE 'TRANSFER'
  END AS method,

  -- Payer name fallback
  COALESCE(NULLIF(TRIM(r.payer_name), ''), c.full_name, 'Unknown Payer') AS payer_name,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM bronze_deduped r
JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
WHERE r.rn = 1
  AND r.repayment_id IS NOT NULL 
  AND TRIM(r.repayment_id) != ''
  AND SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) > 0;
