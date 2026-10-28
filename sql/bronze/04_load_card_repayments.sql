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

CREATE OR REPLACE TABLE card_bronze.card_repayments AS
SELECT 
  repayment_id,
  customer_id,
  paid_at,
  amount,
  method,
  payer_name,
  'card_repayments.csv' AS source_file,
  @batch_id AS batch_id,
  -- Load timestamp recorded in Indian Standard Time (IST, UTC+5:30)
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.card_repayments_raw;

DROP TABLE IF EXISTS card_bronze.card_repayments_raw;
