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

CREATE TABLE IF NOT EXISTS `card_bronze.merchants` (
  merchant_id STRING OPTIONS(description = 'Raw merchant identifier from source file'),
  merchant_name STRING OPTIONS(description = 'Raw merchant business or trade name'),
  category STRING OPTIONS(description = 'Raw merchant category classification'),
  merchant_type STRING OPTIONS(description = 'Raw merchant operating model or tier'),
  city STRING OPTIONS(description = 'Raw merchant location city name or alias'),
  onboarded_date STRING OPTIONS(description = 'Raw date merchant was onboarded to network'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
OPTIONS (
  description = 'Raw merchant ingestion table storing untouched records from merchants.csv with load provenance'
);

DELETE FROM `card_bronze.merchants` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.merchants` (
  merchant_id,
  merchant_name,
  category,
  merchant_type,
  city,
  onboarded_date,
  source_file,
  batch_id,
  load_timestamp
)
SELECT 
  merchant_id,
  merchant_name,
  category,
  merchant_type,
  city,
  onboarded_date,
  'merchants.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.merchants_raw;

DROP TABLE IF EXISTS card_bronze.merchants_raw;
