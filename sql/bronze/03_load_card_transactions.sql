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

CREATE OR REPLACE TABLE card_bronze.card_transactions AS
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
  -- Load timestamp recorded in Indian Standard Time (IST, UTC+5:30)
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.card_transactions_raw;

DROP TABLE IF EXISTS card_bronze.card_transactions_raw;
