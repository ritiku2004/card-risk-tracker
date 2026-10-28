-- =====================================================================
-- 02_load_merchants.sql
-- Ingest raw merchants.csv into card_bronze.merchants
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.merchants_raw (
  merchant_id STRING,
  merchant_name STRING,
  category STRING,
  merchant_type STRING,
  city STRING,
  onboarded_date STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/merchants.csv'],
  skip_leading_rows = 1
);

CREATE OR REPLACE TABLE card_bronze.merchants AS
SELECT 
  merchant_id,
  merchant_name,
  category,
  merchant_type,
  city,
  onboarded_date,
  'merchants.csv' AS source_file,
  @batch_id AS batch_id,
  -- Load timestamp recorded in Indian Standard Time (IST, UTC+5:30)
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.merchants_raw;

DROP TABLE IF EXISTS card_bronze.merchants_raw;
