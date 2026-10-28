-- =====================================================================
-- 01_silver_customers.sql
-- Ingest, cleanse, deduplicate customers and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: CREATE REJECTS TABLE (IF NOT EXISTS)
CREATE TABLE IF NOT EXISTS `card_silver.rejected_records` (
  source_table STRING NOT NULL,
  record_key STRING,
  reason STRING NOT NULL,
  raw_record STRING NOT NULL,
  batch_id STRING,
  load_timestamp DATETIME
);

-- STEP 2: STORE ANY REJECTED CUSTOMER ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_AMOUNT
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
      PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.customers`
)
SELECT 
  'customers' AS source_table,
  NULLIF(TRIM(customer_id), '') AS record_key,
  CASE 
    WHEN customer_id IS NULL OR TRIM(customer_id) = '' THEN 'MISSING_ID'
    WHEN SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
  END AS reason,
  TO_JSON_STRING(t) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM bronze_deduped t
WHERE rn = 1
  AND (
    customer_id IS NULL 
    OR TRIM(customer_id) = ''
    OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0
  );

-- STEP 3: CREATE CLEAN SILVER TABLE
CREATE OR REPLACE TABLE `card_silver.customers` (
  customer_id STRING NOT NULL,
  full_name STRING NOT NULL,
  home_city STRING NOT NULL,
  occupation STRING,
  monthly_income NUMERIC,
  credit_limit NUMERIC NOT NULL,
  customer_since DATE NOT NULL,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (customer_id) NOT ENFORCED
);

-- STEP 4: INSERT ONLY VALID, CLEANED ROWS
INSERT INTO `card_silver.customers` (
  customer_id,
  full_name,
  home_city,
  occupation,
  monthly_income,
  credit_limit,
  customer_since,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.customers`
)
SELECT
  TRIM(t.customer_id) AS customer_id,
  COALESCE(NULLIF(TRIM(t.full_name), ''), 'Unknown Customer') AS full_name,

  -- Resolve city via city_mapping -> city_code
  COALESCE(cc.canonical_city, INITCAP(NULLIF(TRIM(t.home_city), '')), 'Unknown') AS home_city,

  -- Blank strings to NULL
  NULLIF(TRIM(t.occupation), '') AS occupation,

  -- Safe numeric casting
  SAFE_CAST(REGEXP_REPLACE(TRIM(t.monthly_income), r'[^\d\.]', '') AS NUMERIC) AS monthly_income,
  SAFE_CAST(REGEXP_REPLACE(TRIM(t.credit_limit), r'[^\d\.]', '') AS NUMERIC) AS credit_limit,

  -- Multi-format date parsing with fallback
  COALESCE(
    SAFE.PARSE_DATE('%Y-%m-%d', TRIM(t.customer_since)),
    SAFE.PARSE_DATE('%d/%m/%Y', TRIM(t.customer_since)),
    SAFE.PARSE_DATE('%d-%b-%Y', TRIM(t.customer_since)),
    DATE '1970-01-01'
  ) AS customer_since,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM bronze_deduped t
LEFT JOIN `card_silver.city_mapping` cm 
  ON UPPER(TRIM(t.home_city)) = cm.raw_city_alias
LEFT JOIN `card_silver.city_code` cc 
  ON cm.city_code = cc.city_code
WHERE t.rn = 1
  AND t.customer_id IS NOT NULL 
  AND TRIM(t.customer_id) != ''
  AND SAFE_CAST(REGEXP_REPLACE(TRIM(t.credit_limit), r'[^\d\.]', '') AS NUMERIC) > 0;
