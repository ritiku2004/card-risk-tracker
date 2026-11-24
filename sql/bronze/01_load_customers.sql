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
