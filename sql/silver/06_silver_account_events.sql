-- =====================================================================
-- 06_silver_account_events.sql
-- Ingest, cleanse, deduplicate account events and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- Ensure batch idempotency for account events in quarantine log
DELETE FROM card_silver.rejected_records WHERE batch_id = @batch_id AND source_table = 'account_events';

-- STEP 1: STORE REJECTED ACCOUNT EVENT ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_TIMESTAMP -> UNKNOWN_CUSTOMER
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
    WHERE batch_id = @batch_id
),
parsed_fields AS (
  SELECT
    e.*,
    COALESCE(
      SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(e.event_time))
    ) AS parsed_event_time
  FROM bronze_deduped e
)
SELECT 
  'account_events' AS source_table,
  NULLIF(TRIM(e.event_id), '') AS record_key,
  CASE 
    WHEN e.event_id IS NULL OR TRIM(e.event_id) = '' THEN 'MISSING_ID'
    WHEN e.parsed_event_time IS NULL THEN 'INVALID_TIMESTAMP'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
  END AS reason,
  TO_JSON_STRING(e) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_fields e
LEFT JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
WHERE e.rn = 1
  AND (
    e.event_id IS NULL 
    OR TRIM(e.event_id) = ''
    OR e.parsed_event_time IS NULL
    OR c.customer_id IS NULL
  );

-- STEP 2: CREATE CLEAN SILVER ACCOUNT EVENTS TABLE
CREATE TABLE IF NOT EXISTS `card_silver.account_events` (
  event_id STRING NOT NULL OPTIONS(description = 'Unique account lifecycle event identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Cardholder customer identifier tied to event, foreign key to customers'),
  event_time DATETIME NOT NULL OPTIONS(description = 'Event occurrence datetime in Indian Standard Time (Asia/Kolkata)'),
  event_type STRING NOT NULL OPTIONS(description = 'Normalized account event type (e.g. CARD_BLOCKED, PASSWORD_RESET)'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when cleaned in Silver'),
  PRIMARY KEY (event_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
)
OPTIONS (
  description = 'Clean, deduplicated account audit events capturing security and administrative card changes'
);

-- Ensure batch idempotency in silver account events
DELETE FROM `card_silver.account_events` WHERE batch_id = @batch_id;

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
    WHERE batch_id = @batch_id
),
parsed_fields AS (
  SELECT
    e.*,
    COALESCE(
      SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(e.event_time)),
      SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(e.event_time))
    ) AS parsed_event_time
  FROM bronze_deduped e
)
SELECT
  TRIM(e.event_id) AS event_id,
  TRIM(e.customer_id) AS customer_id,
  e.parsed_event_time AS event_time,

  -- Event Type: Normalized to uppercase with fallback
  COALESCE(UPPER(NULLIF(TRIM(e.event_type), '')), 'GENERAL_EVENT') AS event_type,

  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp

FROM parsed_fields e
JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
WHERE e.rn = 1
  AND e.event_id IS NOT NULL 
  AND TRIM(e.event_id) != ''
  AND e.parsed_event_time IS NOT NULL
  AND c.customer_id IS NOT NULL;
