-- =====================================================================
-- 08_load_cards.sql
-- Ingest raw cards.csv into card_bronze.cards
-- =====================================================================

LOAD DATA OVERWRITE card_bronze.cards_raw (
  card_id STRING,
  customer_id STRING,
  card_number STRING,
  expiry STRING,
  cvv STRING,
  card_status STRING,
  issued_date STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/cards.csv'],
  skip_leading_rows = 1
);

DELETE FROM `card_bronze.cards` WHERE batch_id = @batch_id;

INSERT INTO `card_bronze.cards` (
  card_id, customer_id, card_number, expiry, cvv, card_status, issued_date,
  source_file, batch_id, load_timestamp
)
SELECT
  card_id, customer_id, card_number, expiry, cvv, card_status, issued_date,
  'cards.csv' AS source_file,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata') AS load_timestamp
FROM card_bronze.cards_raw;

DROP TABLE IF EXISTS card_bronze.cards_raw;
