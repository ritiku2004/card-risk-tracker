-- =====================================================================
-- 02_silver_merchants.sql
-- Ingest, cleanse, deduplicate merchants and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE ANY REJECTED MERCHANT ROWS (BR-4)
-- Reason: MISSING_ID (if merchant_id is NULL or blank)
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
      PARTITION BY COALESCE(NULLIF(TRIM(merchant_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.merchants`
)
SELECT 
  'merchants' AS source_table,
  NULLIF(TRIM(merchant_id), '') AS record_key,
  'MISSING_ID' AS reason,
  TO_JSON_STRING(m) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM bronze_deduped m
WHERE rn = 1
  AND (merchant_id IS NULL OR TRIM(merchant_id) = '');

-- STEP 2: CREATE CLEAN SILVER MERCHANTS TABLE (DDL WITH PRIMARY KEY)
CREATE OR REPLACE TABLE `card_silver.merchants` (
  merchant_id STRING NOT NULL,
  merchant_name STRING NOT NULL,
  category STRING NOT NULL,
  merchant_type STRING NOT NULL,
  city STRING NOT NULL,
  onboarded_date DATE NOT NULL,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (merchant_id) NOT ENFORCED
);

-- STEP 3: INSERT CLEAN, DEDUPLICATED RECORDS
INSERT INTO `card_silver.merchants` (
  merchant_id,
  merchant_name,
  category,
  merchant_type,
  city,
  onboarded_date,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(merchant_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.merchants`
)
SELECT
  TRIM(m.merchant_id) AS merchant_id,
  COALESCE(NULLIF(TRIM(m.merchant_name), ''), 'Unknown Merchant') AS merchant_name,
  COALESCE(INITCAP(NULLIF(TRIM(m.category), '')), 'General') AS category,
  COALESCE(UPPER(NULLIF(TRIM(m.merchant_type), '')), 'STANDARD') AS merchant_type,

  -- Resolve city via city_mapping -> city_code
  COALESCE(cc.canonical_city, INITCAP(NULLIF(TRIM(m.city), '')), 'Unknown') AS city,

  -- Multi-format date parsing with fallback
  COALESCE(
    SAFE.PARSE_DATE('%Y-%m-%d', TRIM(m.onboarded_date)),
    SAFE.PARSE_DATE('%d/%m/%Y', TRIM(m.onboarded_date)),
    SAFE.PARSE_DATE('%d-%b-%Y', TRIM(m.onboarded_date)),
    DATE '1970-01-01'
  ) AS onboarded_date,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM bronze_deduped m
LEFT JOIN `card_silver.city_mapping` cm 
  ON UPPER(TRIM(m.city)) = cm.raw_city_alias
LEFT JOIN `card_silver.city_code` cc 
  ON cm.city_code = cc.city_code
WHERE m.rn = 1
  AND m.merchant_id IS NOT NULL 
  AND TRIM(m.merchant_id) != '';
