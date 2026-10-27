-- =====================================================================
-- STEP 1: STORE ANY REJECTED MERCHANT ROWS (BR-4)
-- Reason: MISSING_ID (if merchant_id is NULL or blank)
-- =====================================================================
INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(merchant_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.merchants`
)
SELECT 
  'merchants' AS source_table,
  merchant_id AS record_key,
  'MISSING_ID' AS reason,
  TO_JSON_STRING(m) AS raw_record
FROM bronze_deduped m
WHERE rn = 1
  AND (merchant_id IS NULL OR TRIM(merchant_id) = '');

-- =====================================================================
-- STEP 2: CREATE CLEAN SILVER MERCHANTS TABLE (DDL WITH PRIMARY KEY)
-- =====================================================================
CREATE OR REPLACE TABLE `card_silver.merchants` (
  merchant_id STRING NOT NULL,
  merchant_name STRING NOT NULL,
  category STRING NOT NULL,
  merchant_type STRING NOT NULL,
  city STRING NOT NULL,
  onboarded_date DATE NOT NULL,
  PRIMARY KEY (merchant_id) NOT ENFORCED
);

-- =====================================================================
-- STEP 3: INSERT CLEAN, DEDUPLICATED RECORDS
-- =====================================================================
INSERT INTO `card_silver.merchants` (
  merchant_id,
  merchant_name,
  category,
  merchant_type,
  city,
  onboarded_date
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(merchant_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.merchants`
)
SELECT
  TRIM(merchant_id) AS merchant_id,
  TRIM(merchant_name) AS merchant_name,
  INITCAP(TRIM(category)) AS category,
  UPPER(TRIM(merchant_type)) AS merchant_type,

  -- City normalization to the 6 allowed cities
  CASE 
    WHEN REGEXP_CONTAINS(UPPER(TRIM(city)), r'\b(MUM|BOM|MUMBAI|BOMBAY)\b') THEN 'Mumbai'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(city)), r'\b(DEL|DELHI|NEW\s*DELHI)\b') THEN 'Delhi'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(city)), r'\b(BLR|BANG|BENGALURU|BANGALORE)\b') THEN 'Bengaluru'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(city)), r'\b(CHE|MAA|CHENNAI|MADRAS)\b') THEN 'Chennai'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(city)), r'\b(CCU|KOL|CAL|KOLKATA|CALCUTTA)\b') THEN 'Kolkata'
    WHEN REGEXP_CONTAINS(UPPER(TRIM(city)), r'\b(HYD|SEC|HYDERABAD|SECUNDERABAD)\b') THEN 'Hyderabad'
    ELSE INITCAP(TRIM(city))
  END AS city,

  -- Multi-format date parsing (DD/MM/YYYY, YYYY-MM-DD, DD-Mon-YYYY)
  COALESCE(
    SAFE.PARSE_DATE('%Y-%m-%d', TRIM(onboarded_date)),
    SAFE.PARSE_DATE('%d/%m/%Y', TRIM(onboarded_date)),
    SAFE.PARSE_DATE('%d-%b-%Y', TRIM(onboarded_date))
  ) AS onboarded_date

FROM bronze_deduped
WHERE rn = 1
  AND merchant_id IS NOT NULL 
  AND TRIM(merchant_id) != '';