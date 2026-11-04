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

CREATE TABLE IF NOT EXISTS `card_bronze.account_events` (
  event_id STRING OPTIONS(description = 'Raw account event identifier from customer ledger'),
  customer_id STRING OPTIONS(description = 'Raw customer cardholder identifier tied to event'),
  event_time STRING OPTIONS(description = 'Raw unparsed event occurrence timestamp string'),
  event_type STRING OPTIONS(description = 'Raw account event classification string'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
OPTIONS (
  description = 'Raw account events ingestion table capturing customer lifecycle changes with load provenance'
);

DELETE FROM `card_bronze.account_events` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.account_events` (
  event_id,
  customer_id,
  event_time,
  event_type,
  source_file,
  batch_id,
  load_timestamp
)
SELECT 
  event_id,
  customer_id,
  event_time,
  event_type,
  'account_events.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.account_events_raw;

DROP TABLE IF EXISTS card_bronze.account_events_raw;
