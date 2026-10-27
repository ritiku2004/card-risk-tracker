-- =====================================================================
-- STEP 1: CREATE REJECTS TABLE (IF NOT EXISTS)
-- =====================================================================
CREATE TABLE IF NOT EXISTS `card_silver.rejected_records` (
  source_table STRING NOT NULL,
  record_key STRING,
  reason STRING NOT NULL,
  raw_record STRING NOT NULL
);

-- =====================================================================
-- STEP 2: STORE ANY REJECTED CUSTOMER ROWS
-- Reasons: INVALID_CUSTOMER_ID, INVALID_AMOUNT (credit_limit <= 0)
-- =====================================================================
INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(customer_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.customers`
)
SELECT 
  'customers' AS source_table,
  customer_id AS record_key,
  CASE 
    WHEN customer_id IS NULL OR TRIM(customer_id) = '' THEN 'MISSING_ID'
    WHEN SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
  END AS reason,
  TO_JSON_STRING(t) AS raw_record
FROM bronze_deduped t
WHERE rn = 1
  AND (
    customer_id IS NULL 
    OR TRIM(customer_id) = ''
    OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0
  );

-- =====================================================================
-- STEP 3: CREATE CLEAN SILVER TABLE
-- =====================================================================
CREATE OR REPLACE TABLE `card_silver.customers` (
  customer_id STRING NOT NULL,
  full_name STRING NOT NULL,
  home_city STRING NOT NULL,
  occupation STRING,
  monthly_income NUMERIC,
  credit_limit NUMERIC NOT NULL,
  customer_since DATE NOT NULL,
  PRIMARY KEY (customer_id) NOT ENFORCED
);

-- =====================================================================
-- STEP 4: INSERT ONLY VALID, CLEANED ROWS
-- =====================================================================
INSERT INTO `card_silver.customers` (
  customer_id,
  full_name,
  home_city,
  occupation,
  monthly_income,
  credit_limit,
  customer_since
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(customer_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.customers`
)
SELECT
  TRIM(customer_id) AS customer_id,
  TRIM(full_name) AS full_name,

  -- City normalization to 6 allowed cities
  CASE 
    WHEN REGEXP_CONTAINS(UPPER(TRIM(home_city)), r'\b(MUM|BOM|MUMBAI|BOMBAY)\b') THEN 'Mumbai'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(home_city)), r'\b(DEL|DELHI|NEW\s*DELHI)\b') THEN 'Delhi'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(home_city)), r'\b(BLR|BANG|BENGALURU|BANGALORE)\b') THEN 'Bengaluru'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(home_city)), r'\b(CHE|MAA|CHENNAI|MADRAS)\b') THEN 'Chennai'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(home_city)), r'\b(CCU|KOL|CAL|KOLKATA|CALCUTTA)\b') THEN 'Kolkata'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(home_city)), r'\b(HYD|SEC|HYDERABAD|SECUNDERABAD)\b') THEN 'Hyderabad'
    ELSE INITCAP(TRIM(home_city))
  END AS home_city,

  -- Blanks to NULL
  NULLIF(TRIM(occupation), '') AS occupation,

  -- Numeric casting
  SAFE_CAST(REGEXP_REPLACE(TRIM(monthly_income), r'[^\d\.]', '') AS NUMERIC) AS monthly_income,
  SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) AS credit_limit,

  -- Multi-format date parsing (DD/MM/YYYY, YYYY-MM-DD, DD-Mon-YYYY)
  COALESCE(
    SAFE.PARSE_DATE('%Y-%m-%d', TRIM(customer_since)),
    SAFE.PARSE_DATE('%d/%m/%Y', TRIM(customer_since)),
    SAFE.PARSE_DATE('%d-%b-%Y', TRIM(customer_since))
  ) AS customer_since

FROM bronze_deduped
WHERE rn = 1
  AND customer_id IS NOT NULL 
  AND TRIM(customer_id) != ''
  AND SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) > 0;