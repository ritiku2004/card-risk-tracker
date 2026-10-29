-- =====================================================================
-- 04_load_card_repayments.sql
-- Ingest raw card_repayments.csv into card_bronze.card_repayments
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.card_repayments_raw (
  repayment_id STRING,
  customer_id STRING,
  paid_at STRING,
  amount STRING,
  method STRING,
  payer_name STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/card_repayments.csv'],
  skip_leading_rows = 1
);

CREATE TABLE IF NOT EXISTS `card_bronze.card_repayments` (
  repayment_id STRING OPTIONS(description = 'Raw repayment identifier from source file'),
  customer_id STRING OPTIONS(description = 'Raw customer cardholder identifier receiving repayment'),
  paid_at STRING OPTIONS(description = 'Raw unparsed payment processing timestamp string'),
  amount STRING OPTIONS(description = 'Raw unparsed payment credit amount string'),
  method STRING OPTIONS(description = 'Raw payment method string (e.g. CASH, TRANSFER)'),
  payer_name STRING OPTIONS(description = 'Raw name of person or entity making card payment'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
OPTIONS (
  description = 'Raw card repayments ingestion table storing untouched records from card_repayments.csv'
);

DELETE FROM `card_bronze.card_repayments` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.card_repayments` (
  repayment_id,
  customer_id,
  paid_at,
  amount,
  method,
  payer_name,
  source_file,
  batch_id,
  load_timestamp
)
SELECT 
  repayment_id,
  customer_id,
  paid_at,
  amount,
  method,
  payer_name,
  'card_repayments.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.card_repayments_raw;

DROP TABLE IF EXISTS card_bronze.card_repayments_raw;
