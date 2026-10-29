-- =====================================================================
-- 02_silver_merchants.sql
-- Ingest, cleanse, deduplicate merchants and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE REJECTED MERCHANT ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_DATE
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
    WHERE batch_id = @batch_id
),
parsed_dates AS (
  SELECT
    m.*,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(m.onboarded_date)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(m.onboarded_date)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(m.onboarded_date))
    ) AS parsed_onboarded_date
  FROM bronze_deduped m
)
SELECT 
  'merchants' AS source_table,
  NULLIF(TRIM(merchant_id), '') AS record_key,
  CASE 
    WHEN merchant_id IS NULL OR TRIM(merchant_id) = '' THEN 'MISSING_ID'
    WHEN parsed_onboarded_date IS NULL THEN 'INVALID_DATE'
  END AS reason,
  TO_JSON_STRING(m) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_dates m
WHERE rn = 1
  AND (
    merchant_id IS NULL 
    OR TRIM(merchant_id) = ''
    OR parsed_onboarded_date IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER MERCHANTS TABLE (DDL WITH PRIMARY KEY)
CREATE OR REPLACE TABLE `card_silver.merchants` (
  merchant_id STRING NOT NULL OPTIONS(description = 'Unique standardized merchant identifier'),
  merchant_name STRING NOT NULL OPTIONS(description = 'Cleaned merchant trade name'),
  category STRING NOT NULL OPTIONS(description = 'Merchant business category (e.g. Dining, Electronics, Travel)'),
  merchant_type STRING NOT NULL OPTIONS(description = 'Merchant tier or operating status (e.g. HIGH_RISK, STANDARD)'),
  city STRING NOT NULL OPTIONS(description = 'Standardized 3-letter city code where merchant operates, foreign key to city_code'),
  onboarded_date DATE NOT NULL OPTIONS(description = 'Calendar date merchant was accepted into network'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when cleaned in Silver'),
  PRIMARY KEY (merchant_id) NOT ENFORCED,
  FOREIGN KEY (city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
OPTIONS (
  description = 'Clean, deduplicated merchant dimension table with standardized city codes and categories'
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
    WHERE batch_id = @batch_id
),
parsed_dates AS (
  SELECT
    m.*,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(m.onboarded_date)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(m.onboarded_date)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(m.onboarded_date))
    ) AS parsed_onboarded_date
  FROM bronze_deduped m
)
SELECT
  TRIM(m.merchant_id) AS merchant_id,
  COALESCE(NULLIF(TRIM(m.merchant_name), ''), 'Unknown Merchant') AS merchant_name,
  COALESCE(INITCAP(NULLIF(TRIM(m.category), '')), 'General') AS category,
  COALESCE(UPPER(NULLIF(TRIM(m.merchant_type), '')), 'STANDARD') AS merchant_type,

  -- Resolve standardized city_code via city_mapping -> city_code
  COALESCE(cm.city_code, NULLIF(UPPER(TRIM(m.city)), ''), 'UNKNOWN') AS city,

  -- Validated parsed onboarded date
  m.parsed_onboarded_date AS onboarded_date,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM parsed_dates m
LEFT JOIN `card_silver.city_mapping` cm 
  ON UPPER(TRIM(m.city)) = cm.raw_city_alias
LEFT JOIN `card_silver.city_code` cc 
  ON cm.city_code = cc.city_code
WHERE m.rn = 1
  AND m.merchant_id IS NOT NULL 
  AND TRIM(m.merchant_id) != ''
  AND m.parsed_onboarded_date IS NOT NULL;
