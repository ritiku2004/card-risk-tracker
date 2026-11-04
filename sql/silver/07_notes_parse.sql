-- =====================================================================
-- 07_notes_parse.sql
-- Description: Parse unstructured customer service notes from bronze.notes_raw (BR-3)
-- Architecture:
--   Source: card_bronze.notes_raw (file_name, raw_text)
--   Destination: card_silver.notes (note_id, customer_id, merchant_id, note_date, note_type, note_text)
--   Quarantine: Routes unparseable notes (missing both customer AND merchant, or missing valid date) to card_silver.rejected_records
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- Ensure batch idempotency for notes in quarantine log
DELETE FROM card_silver.rejected_records WHERE batch_id = @batch_id AND source_table = 'notes_raw';

-- STEP 1: STORE REJECTED NOTES IN REJECTED_RECORDS (BR-4)
-- Precedence: MISSING_ID -> INVALID_DATE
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
    file_name,
    raw_text,
    load_timestamp,
    REGEXP_REPLACE(file_name, r'\.txt$', '') AS note_id,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Customer\s*ID\s*:\s*([A-Za-z0-9_-]+)')), '') AS customer_id,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Merchant\s*(?:ID)?\s*:\s*([A-Za-z0-9_-]+)')), '') AS merchant_id,
    COALESCE(
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d %b %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d %B %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)')))
    ) AS parsed_note_date,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.notes_raw`
    WHERE batch_id = @batch_id
)
SELECT 
  'notes_raw' AS source_table,
  note_id AS record_key,
  CASE 
    WHEN customer_id IS NULL AND merchant_id IS NULL THEN 'MISSING_ID'
    WHEN parsed_note_date IS NULL THEN 'INVALID_DATE'
  END AS reason,
  TO_JSON_STRING(STRUCT(file_name, raw_text, load_timestamp)) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_candidates
WHERE rn = 1
  AND (
    (customer_id IS NULL AND merchant_id IS NULL)
    OR parsed_note_date IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER NOTES TABLE
CREATE TABLE IF NOT EXISTS `card_silver.notes` (
  note_id STRING NOT NULL OPTIONS(description = 'Extracted note identifier parsed from file basename (e.g. note_01)'),
  customer_id STRING OPTIONS(description = 'Parsed cardholder customer identifier if referenced in note body'),
  merchant_id STRING OPTIONS(description = 'Parsed merchant identifier if referenced in note body'),
  note_date DATE NOT NULL OPTIONS(description = 'Date parsed from note header in Indian Standard Time (Asia/Kolkata)'),
  note_type STRING OPTIONS(description = 'Categorical note type extracted from header (e.g. Complaint, Dispute Inquiry)'),
  note_text STRING NOT NULL OPTIONS(description = 'Free-form customer support narrative captured following separator'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when cleaned in Silver'),
  PRIMARY KEY (note_id) NOT ENFORCED
)
OPTIONS (
  description = 'Structured silver representations of semi-structured customer service and dispute support notes'
);

-- Ensure batch idempotency in silver notes
DELETE FROM `card_silver.notes` WHERE batch_id = @batch_id;

-- STEP 3: INSERT CLEAN, DEDUPLICATED PARSED NOTES INTO SILVER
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
    REGEXP_REPLACE(file_name, r'\.txt$', '') AS note_id,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Customer\s*ID\s*:\s*([A-Za-z0-9_-]+)')), '') AS customer_id,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Merchant\s*(?:ID)?\s*:\s*([A-Za-z0-9_-]+)')), '') AS merchant_id,
    COALESCE(
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d %b %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
      SAFE.PARSE_DATE('%d %B %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)')))
    ) AS parsed_note_date,
    NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Note\s*type\s*:\s*([^\n\r]+)')), '') AS note_type,
    COALESCE(NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?s)---\s*\n?(.*)')), ''), TRIM(raw_text)) AS note_text,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.notes_raw`
    WHERE batch_id = @batch_id
)
SELECT 
  note_id,
  customer_id,
  merchant_id,
  parsed_note_date AS note_date,
  note_type,
  note_text,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_candidates
WHERE rn = 1
  AND (customer_id IS NOT NULL OR merchant_id IS NOT NULL)
  AND parsed_note_date IS NOT NULL;
