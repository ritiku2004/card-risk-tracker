-- =====================================================================
-- 07_notes_parse.sql
-- Description: Parses unstructured notes from card_bronze.notes_raw into 
--              structured entity card_silver.notes.
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE REJECTED NOTE ROWS (BR-4)
-- Rejection Reason: MISSING_ID (if both Customer ID and Merchant ID cannot be parsed)
INSERT INTO `card_silver.rejected_records` (
  source_table,
  record_key,
  reason,
  raw_record,
  batch_id,
  load_timestamp
)
WITH parsed_candidates AS (
  SELECT
    REPLACE(file_name, '.txt', '') AS note_id,
    TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Customer\s*ID\s*:\s*([A-Za-z0-9_-]+)')) AS customer_id,
    TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Merchant\s*(?:ID)?\s*:\s*([A-Za-z0-9_-]+)')) AS merchant_id,
    raw_text,
    file_name,
    load_timestamp,
    ROW_NUMBER() OVER (
      PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.notes_raw`
)
SELECT
  'notes_raw' AS source_table,
  note_id AS record_key,
  'MISSING_ID' AS reason,
  TO_JSON_STRING(STRUCT(file_name, raw_text, load_timestamp)) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_candidates
WHERE rn = 1
  AND (customer_id IS NULL OR customer_id = '')
  AND (merchant_id IS NULL OR merchant_id = '');

-- STEP 2: CREATE CLEAN SILVER NOTES TABLE
CREATE OR REPLACE TABLE `card_silver.notes` (
  note_id STRING NOT NULL,
  customer_id STRING,
  merchant_id STRING,
  note_date DATE,
  note_type STRING,
  note_text STRING,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (note_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (merchant_id) REFERENCES `card_silver.merchants`(merchant_id) NOT ENFORCED
)
OPTIONS (
  description = 'Parsed structured notes extracted from card_bronze.notes_raw'
);

-- STEP 3: INSERT VALID PARSED NOTES INTO SILVER
INSERT INTO `card_silver.notes` (
  note_id,
  customer_id,
  merchant_id,
  note_date,
  note_type,
  note_text,
  batch_id,
  load_timestamp
)
WITH parsed_candidates AS (
  SELECT
    REPLACE(file_name, '.txt', '') AS note_id,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Customer\s*ID\s*:\s*([A-Za-z0-9_-]+)')), '') AS customer_id,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Merchant\s*(?:ID)?\s*:\s*([A-Za-z0-9_-]+)')), '') AS merchant_id,
    
    -- Multi-format date parsing with fallback to current date
    COALESCE(
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d %b %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d %B %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      CURRENT_DATE("Asia/Kolkata")
    ) AS note_date,

    -- Note type with fallback
    COALESCE(UPPER(NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Note\s*type\s*:\s*([^\n\r]+)')), '')), 'GENERAL_NOTE') AS note_type,

    -- Note body text extracted after header separator '---'
    COALESCE(NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'---\s*([\s\S]*)')), ''), 'No body text provided') AS note_text,

    ROW_NUMBER() OVER (
      PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.notes_raw`
)
SELECT
  note_id,
  customer_id,
  merchant_id,
  note_date,
  note_type,
  note_text,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_candidates
WHERE rn = 1
  AND (customer_id IS NOT NULL OR merchant_id IS NOT NULL);
