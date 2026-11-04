-- =====================================================================
-- 03_load_card_transactions.sql
-- Ingest raw card_transactions.csv into card_bronze.card_transactions
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.card_transactions_raw (
  txn_id STRING,
  customer_id STRING,
  txn_timestamp STRING,
  amount STRING,
  merchant_id STRING,
  channel STRING,
  txn_city STRING,
  status STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/card_transactions.csv'],
  skip_leading_rows = 1
);

CREATE TABLE IF NOT EXISTS `card_bronze.card_transactions` (
  txn_id STRING OPTIONS(description = 'Raw transaction identifier from payment gateway'),
  customer_id STRING OPTIONS(description = 'Raw customer cardholder identifier'),
  txn_timestamp STRING OPTIONS(description = 'Raw unparsed transaction timestamp string'),
  amount STRING OPTIONS(description = 'Raw unparsed transaction amount string with potential currency symbols'),
  merchant_id STRING OPTIONS(description = 'Raw merchant identifier where payment was processed'),
  channel STRING OPTIONS(description = 'Raw payment channel (e.g. ONLINE, IN_STORE)'),
  txn_city STRING OPTIONS(description = 'Raw swipe location city name or airport code'),
  status STRING OPTIONS(description = 'Raw authorization status string'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
OPTIONS (
  description = 'Raw card transaction attempts ingestion table storing untouched records from card_transactions.csv'
);

DELETE FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.card_transactions` (
  txn_id,
  customer_id,
  txn_timestamp,
  amount,
  merchant_id,
  channel,
  txn_city,
  status,
  source_file,
  batch_id,
  load_timestamp
)
SELECT 
  txn_id,
  customer_id,
  txn_timestamp,
  amount,
  merchant_id,
  channel,
  txn_city,
  status,
  'card_transactions.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.card_transactions_raw;

DROP TABLE IF EXISTS card_bronze.card_transactions_raw;
