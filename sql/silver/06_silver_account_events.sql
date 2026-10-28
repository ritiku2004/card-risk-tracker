-- =====================================================================
-- 06_silver_account_events.sql
-- Ingest, cleanse, deduplicate account events and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- STEP 1: STORE REJECTED ACCOUNT EVENT ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> UNKNOWN_CUSTOMER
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
      PARTITION BY COALESCE(NULLIF(TRIM(event_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.account_events`
)
SELECT 
  'account_events' AS source_table,
  NULLIF(TRIM(e.event_id), '') AS record_key,
  CASE 
    WHEN e.event_id IS NULL OR TRIM(e.event_id) = '' THEN 'MISSING_ID'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
  END AS reason,
  TO_JSON_STRING(e) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM bronze_deduped e
LEFT JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
WHERE e.rn = 1
  AND (
    e.event_id IS NULL 
    OR TRIM(e.event_id) = '' 
    OR c.customer_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER ACCOUNT EVENTS TABLE
CREATE OR REPLACE TABLE `card_silver.account_events` (
  event_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  event_time TIMESTAMP NOT NULL,
  event_type STRING NOT NULL,
  batch_id STRING NOT NULL,
  load_timestamp DATETIME NOT NULL,
  PRIMARY KEY (event_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
);

-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
INSERT INTO `card_silver.account_events` (
  event_id,
  customer_id,
  event_time,
  event_type,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(event_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.account_events`
)
SELECT
  TRIM(e.event_id) AS event_id,
  TRIM(e.customer_id) AS customer_id,

  -- Multi-format timestamp parsing with fallback
  COALESCE(
    SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M:%S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M:%S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M', TRIM(e.event_time)),
    TIMESTAMP(DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata"), "Asia/Kolkata")
  ) AS event_time,

  -- Event Type: Normalized to uppercase with fallback
  COALESCE(UPPER(NULLIF(TRIM(e.event_type), '')), 'GENERAL_EVENT') AS event_type,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM bronze_deduped e
JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
WHERE e.rn = 1
  AND e.event_id IS NOT NULL 
  AND TRIM(e.event_id) != '';
