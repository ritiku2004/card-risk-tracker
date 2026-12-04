-- =====================================================================
-- 01_create_watermark_tables.sql
-- Ingestion Ledger & Watermark Control Tables for Incremental Pipeline
-- Dataset: card_bronze
-- =====================================================================

CREATE TABLE IF NOT EXISTS `card_bronze.gcs_ingestion_log` (
  file_uri STRING NOT NULL OPTIONS(description = 'Full GCS URI of the ingested object, e.g. gs://bucket/raw_data/customers.csv'),
  file_name STRING NOT NULL OPTIONS(description = 'Base filename of the GCS object'),
  entity_type STRING NOT NULL OPTIONS(description = 'Mapped entity: customers, customer_contact, cards, merchants, card_transactions, card_repayments, disputes, account_events, notes'),
  file_etag STRING NOT NULL OPTIONS(description = 'GCS object ETag / MD5 checksum for change detection'),
  gcs_generation_id INT64 NOT NULL OPTIONS(description = 'Monotonically increasing GCS object generation number'),
  file_size_bytes INT64 NOT NULL OPTIONS(description = 'Size of file in bytes'),
  gcs_updated_time TIMESTAMP NOT NULL OPTIONS(description = 'GCS object updated_time in UTC'),
  batch_id STRING NOT NULL OPTIONS(description = 'Unified batch identifier (e.g. B_YYMMDD_HHMM)'),
  status STRING NOT NULL OPTIONS(description = 'Execution state: PENDING, INGESTED, SKIPPED, FAILED'),
  row_count INT64 OPTIONS(description = 'Number of raw records extracted into Bronze'),
  error_message STRING OPTIONS(description = 'Failure details if status is FAILED'),
  ingested_at DATETIME NOT NULL OPTIONS(description = 'Ingestion timestamp in Indian Standard Time (Asia/Kolkata)')
)
PARTITION BY DATE(ingested_at)
OPTIONS (
  description = 'Audit and state-tracking ledger for GCS file arrivals to ensure strictly once, incremental ingestion'
);

CREATE TABLE IF NOT EXISTS `card_bronze.pipeline_watermark` (
  entity_name STRING NOT NULL OPTIONS(description = 'Entity or pipeline stage identifier'),
  last_batch_id STRING NOT NULL OPTIONS(description = 'Most recent successfully processed Batch ID'),
  last_high_watermark_timestamp DATETIME OPTIONS(description = 'High-watermark event timestamp (e.g. MAX txn_timestamp)'),
  cumulative_rows_bronze INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Cumulative records ingested into Bronze'),
  cumulative_rows_silver INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Cumulative valid records appended to Silver'),
  cumulative_rows_rejected INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Cumulative invalid records quarantined'),
  last_discrepancy_count INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Conservation discrepancy count (must be 0)'),
  updated_at DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when state was updated'),
  PRIMARY KEY (entity_name) NOT ENFORCED
)
OPTIONS (
  description = 'Tracks high-watermarks, cumulative counts, and BR-4 conservation invariants across pipeline runs'
);
