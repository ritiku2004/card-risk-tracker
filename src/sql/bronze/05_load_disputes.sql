-- =====================================================================
-- 05_load_disputes.sql
-- Ingest raw disputes.csv into card_bronze.disputes
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.disputes_raw (
  dispute_id STRING,
  customer_id STRING,
  txn_id STRING,
  dispute_date STRING,
  reason STRING,
  status STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/disputes.csv'],
  skip_leading_rows = 1
);

CREATE TABLE IF NOT EXISTS `card_bronze.disputes` (
  dispute_id STRING OPTIONS(description = 'Raw dispute ticket identifier from dispute logging system'),
  customer_id STRING OPTIONS(description = 'Raw customer cardholder identifier lodging dispute'),
  txn_id STRING OPTIONS(description = 'Raw transaction identifier under dispute'),
  dispute_date STRING OPTIONS(description = 'Raw unparsed dispute filing date string'),
  reason STRING OPTIONS(description = 'Raw dispute reason text classification'),
  status STRING OPTIONS(description = 'Raw dispute investigation status string'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
OPTIONS (
  description = 'Raw dispute cases ingestion table storing untouched records from disputes.csv with load provenance'
);

DELETE FROM `card_bronze.disputes` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.disputes` (
  dispute_id,
  customer_id,
  txn_id,
  dispute_date,
  reason,
  status,
  source_file,
  batch_id,
  load_timestamp
)
SELECT 
  dispute_id,
  customer_id,
  txn_id,
  dispute_date,
  reason,
  status,
  'disputes.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.disputes_raw;

DROP TABLE IF EXISTS card_bronze.disputes_raw;
