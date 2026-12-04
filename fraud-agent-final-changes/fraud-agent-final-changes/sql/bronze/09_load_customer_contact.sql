-- =====================================================================
-- 09_load_customer_contact.sql
-- Ingest raw customer_contact.csv into card_bronze.customer_contact
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.customer_contact_raw (
  customer_id STRING,
  date_of_birth STRING,
  phone STRING,
  email STRING,
  address STRING,
  pincode STRING,
  pan_number STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/customer_contact.csv'],
  skip_leading_rows = 1
);

DELETE FROM `card_bronze.customer_contact` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.customer_contact` (
  customer_id, date_of_birth, phone, email, address, pincode, pan_number,
  source_file, batch_id, load_timestamp
)
SELECT
  customer_id, date_of_birth, phone, email, address, pincode, pan_number,
  'customer_contact.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata') AS load_timestamp
FROM card_bronze.customer_contact_raw;

DROP TABLE IF EXISTS card_bronze.customer_contact_raw;
