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

CREATE OR REPLACE TABLE card_bronze.disputes AS
SELECT 
  dispute_id,
  customer_id,
  txn_id,
  dispute_date,
  reason,
  status,
  'disputes.csv' AS source_file,
  @batch_id AS batch_id,
  -- Load timestamp recorded in Indian Standard Time (IST, UTC+5:30)
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM card_bronze.disputes_raw;

DROP TABLE IF EXISTS card_bronze.disputes_raw;
