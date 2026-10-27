-- =====================================================================
-- STEP 1: STORE REJECTED ACCOUNT EVENT ROWS (BR-4)
-- Rejection Reasons: UNKNOWN_CUSTOMER, MISSING_ID
-- =====================================================================
INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(event_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.account_events`
)
SELECT 
  'account_events' AS source_table,
  e.event_id AS record_key,
  CASE 
    WHEN e.event_id IS NULL OR TRIM(e.event_id) = '' THEN 'MISSING_ID'
    WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
  END AS reason,
  TO_JSON_STRING(e) AS raw_record
FROM bronze_deduped e
LEFT JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
WHERE e.rn = 1
  AND (
    e.event_id IS NULL 
    OR TRIM(e.event_id) = '' 
    OR c.customer_id IS NULL
  );

-- =====================================================================
-- STEP 2: CREATE CLEAN SILVER ACCOUNT EVENTS TABLE
-- =====================================================================
CREATE OR REPLACE TABLE `card_silver.account_events` (
  event_id STRING NOT NULL,
  customer_id STRING NOT NULL,
  event_time TIMESTAMP NOT NULL,
  event_type STRING NOT NULL,
  PRIMARY KEY (event_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
);

-- =====================================================================
-- STEP 3: INSERT CLEAN, VALIDATED RECORDS INTO SILVER
-- =====================================================================
INSERT INTO `card_silver.account_events` (
  event_id,
  customer_id,
  event_time,
  event_type
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(PARTITION BY TRIM(event_id) ORDER BY load_timestamp DESC) AS rn
  FROM `card_bronze.account_events`
)
SELECT
  TRIM(e.event_id) AS event_id,
  TRIM(e.customer_id) AS customer_id,

  -- Multi-format timestamp parsing
  COALESCE(
    SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d-%b-%Y %H:%M:%S', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M', TRIM(e.event_time)),
    SAFE.PARSE_TIMESTAMP('%d/%m/%Y %H:%M:%S', TRIM(e.event_time))
  ) AS event_time,

  -- Event Type: Allowed values per specification
  UPPER(TRIM(e.event_type)) AS event_type

FROM bronze_deduped e
JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
WHERE e.rn = 1
  AND e.event_id IS NOT NULL 
  AND TRIM(e.event_id) != '';