-- =====================================================================
-- STEP 1: STORE REJECTED REPAYMENT ROWS (BR-4)
-- Rejection Reasons: UNKNOWN_CUSTOMER, INVALID_AMOUNT
-- =====================================================================
INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(repayment_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.card_repayments`
)
SELECT 
  'card_repayments' AS source_table,
  r.repayment_id AS record_key,
  CASE 
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
    WHEN SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
  END AS reason,
  TO_JSON_STRING(r) AS raw_record
FROM bronze_deduped r
LEFT JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
WHERE r.rn = 1
  AND (
    c.customer_id IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) <= 0
  );

-- =====================================================================
-- STEP 2: CREATE CLEAN SILVER REPAYMENTS TABLE
-- =====================================================================
CREATE OR REPLACE TABLE `card_silver.card_repayments` (
  repayment_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  paid_at TIMESTAMP NOT NULL,
  amount NUMERIC NOT NULL,
  method STRING NOT NULL,
  payer_name STRING NOT NULL,
  PRIMARY KEY (repayment_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
);

-- =====================================================================
-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
-- =====================================================================
INSERT INTO `card_silver.card_repayments` (
  repayment_id,
  customer_id,
  paid_at,
  amount,
  method,
  payer_name
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(repayment_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.card_repayments`
)
SELECT
  TRIM(r.repayment_id) AS repayment_id,
  TRIM(r.customer_id) AS customer_id,

  -- Multi-format timestamp parsing
  COALESCE(
    SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M:%S', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M', TRIM(r.paid_at)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M:%S', TRIM(r.paid_at))
  ) AS paid_at,

  -- Numeric casting (strips ₹, commas)
  SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) AS amount,

  -- Method: Allowed values strictly CASH or TRANSFER
  CASE 
    WHEN UPPER(TRIM(r.method)) = 'CASH' THEN 'CASH'
    ELSE 'TRANSFER'
  END AS method,

  TRIM(r.payer_name) AS payer_name

FROM bronze_deduped r
JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
WHERE r.rn = 1
  AND SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) > 0;