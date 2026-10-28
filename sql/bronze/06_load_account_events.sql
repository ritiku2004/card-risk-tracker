-- =====================================================================
-- 06_load_account_events.sql
-- Ingest raw account_events.csv into card_bronze.account_events
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.account_events_raw (
  event_id STRING,
  customer_id STRING,
  event_time STRING,
  event_type STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/account_events.csv'],
  skip_leading_rows = 1
);

CREATE OR REPLACE TABLE card_bronze.account_events AS
SELECT 
  event_id,
  customer_id,
  event_time,
  event_type,
  'account_events.csv' AS source_file,
  @batch_id AS batch_id,
  -- Load timestamp recorded in Indian Standard Time (IST, UTC+5:30)
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.account_events_raw;

DROP TABLE IF EXISTS card_bronze.account_events_raw;
