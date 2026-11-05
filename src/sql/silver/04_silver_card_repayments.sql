-- =====================================================================
-- 04_silver_card_repayments.sql
-- Ingest, cleanse, deduplicate repayments and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- Partitioning & Clustering: Partitioned by DATE(paid_at), clustered by customer_id
-- =====================================================================

-- Ensure batch idempotency for repayments in quarantine log
DELETE FROM card_silver.rejected_records WHERE batch_id = @batch_id AND source_table = 'card_repayments';

-- STEP 1: STORE REJECTED REPAYMENT ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_AMOUNT -> INVALID_TIMESTAMP -> UNKNOWN_CUSTOMER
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
    WHERE batch_id = @batch_id
),
parsed_fields AS (
  SELECT
    r.*,
    COALESCE(
      SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(r.paid_at))
    ) AS parsed_paid_at,
    SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
  FROM bronze_deduped r
)
SELECT 
  'card_repayments' AS source_table,
  NULLIF(TRIM(r.repayment_id), '') AS record_key,
  CASE 
    WHEN r.repayment_id IS NULL OR TRIM(r.repayment_id) = '' THEN 'MISSING_ID'
    WHEN r.parsed_amount IS NULL OR r.parsed_amount <= 0 THEN 'INVALID_AMOUNT'
    WHEN r.parsed_paid_at IS NULL THEN 'INVALID_TIMESTAMP'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
  END AS reason,
  TO_JSON_STRING(r) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_fields r
LEFT JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
WHERE r.rn = 1
  AND (
    r.repayment_id IS NULL 
    OR TRIM(r.repayment_id) = ''
    OR r.parsed_amount IS NULL 
    OR r.parsed_amount <= 0
    OR r.parsed_paid_at IS NULL
    OR c.customer_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER REPAYMENTS TABLE
CREATE TABLE IF NOT EXISTS `card_silver.card_repayments` (
  repayment_id STRING NOT NULL OPTIONS(description = 'Unique repayment transaction identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Customer cardholder identifier receiving payment credit, foreign key to customers'),
  paid_at DATETIME NOT NULL OPTIONS(description = 'Repayment processing datetime in Indian Standard Time (Asia/Kolkata)'),
  amount NUMERIC NOT NULL OPTIONS(description = 'Repayment currency amount in INR (strictly positive)'),
  method STRING NOT NULL OPTIONS(description = 'Payment method normalized strictly to CASH or TRANSFER'),
  payer_name STRING NOT NULL OPTIONS(description = 'Cleaned name of individual or entity funding the repayment'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when cleaned in Silver'),
  PRIMARY KEY (repayment_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
)
PARTITION BY DATE(paid_at)
CLUSTER BY customer_id
OPTIONS (
  description = 'Clean, deduplicated, and validated credit card repayments table tracking card balance payoffs'
);

-- Ensure batch idempotency in silver repayments
DELETE FROM `card_silver.card_repayments` WHERE batch_id = @batch_id;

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
    WHERE batch_id = @batch_id
),
parsed_fields AS (
  SELECT
    r.*,
    COALESCE(
      SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(r.paid_at)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(r.paid_at))
    ) AS parsed_paid_at,
    SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
  FROM bronze_deduped r
)
SELECT
  TRIM(r.repayment_id) AS repayment_id,
  TRIM(r.customer_id) AS customer_id,
  r.parsed_paid_at AS paid_at,
  r.parsed_amount AS amount,

  -- Method: Allowed values strictly CASH or TRANSFER
  CASE 
    WHEN UPPER(TRIM(r.method)) = 'CASH' THEN 'CASH'
    ELSE 'TRANSFER'
  END AS method,

  -- Payer name fallback
  COALESCE(NULLIF(TRIM(r.payer_name), ''), c.full_name, 'Unknown Payer') AS payer_name,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM parsed_fields r
JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
WHERE r.rn = 1
  AND r.repayment_id IS NOT NULL 
  AND TRIM(r.repayment_id) != ''
  AND r.parsed_amount > 0
  AND r.parsed_paid_at IS NOT NULL
  AND c.customer_id IS NOT NULL;
