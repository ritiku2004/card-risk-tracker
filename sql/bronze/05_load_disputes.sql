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
