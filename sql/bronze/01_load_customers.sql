-- =====================================================================
-- 01_load_customers.sql
-- Ingest raw customers.csv into card_bronze.customers
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.customers_raw (
  customer_id STRING,
  full_name STRING,
  home_city STRING,
  occupation STRING,
  monthly_income STRING,
  credit_limit STRING,
  customer_since STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/customers.csv'],
  skip_leading_rows = 1
);

CREATE TABLE IF NOT EXISTS `card_bronze.customers` (
  customer_id STRING OPTIONS(description = 'Raw customer identifier from source file'),
  full_name STRING OPTIONS(description = 'Raw customer full name as ingested'),
  home_city STRING OPTIONS(description = 'Raw customer home city name or alias'),
  occupation STRING OPTIONS(description = 'Raw customer occupation or profession'),
  monthly_income STRING OPTIONS(description = 'Raw unparsed monthly income string'),
  credit_limit STRING OPTIONS(description = 'Raw unparsed assigned card credit limit'),
  customer_since STRING OPTIONS(description = 'Raw date customer relationship started'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
OPTIONS (
  description = 'Raw customer ingestion table storing untouched records from customers.csv with load provenance'
);

DELETE FROM `card_bronze.customers` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.customers` (
  customer_id,
  full_name,
  home_city,
  occupation,
  monthly_income,
  credit_limit,
  customer_since,
  source_file,
  batch_id,
  load_timestamp
)
SELECT 
  customer_id,
  full_name,
  home_city,
  occupation,
  monthly_income,
  credit_limit,
  customer_since,
  'customers.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.customers_raw;

DROP TABLE IF EXISTS card_bronze.customers_raw;
