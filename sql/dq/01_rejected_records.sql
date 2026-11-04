-- =====================================================================
-- 01_rejected_records.sql
-- Description: Standalone DDL for card_silver.rejected_records quarantine table (BR-4)
-- Formula: Holds unlinked, corrupt, or invalid rows across all Bronze entities
-- =====================================================================

CREATE TABLE IF NOT EXISTS `card_silver.rejected_records` (
  source_table STRING NOT NULL OPTIONS(description = 'Source entity name that generated the rejection (e.g. customers, card_transactions)'),
  record_key STRING OPTIONS(description = 'Entity primary key value or NULL if missing/blank'),
  reason STRING NOT NULL OPTIONS(description = 'Reason code for quarantine (MISSING_ID, INVALID_AMOUNT, UNKNOWN_CUSTOMER, UNKNOWN_MERCHANT, UNKNOWN_TRANSACTION, INVALID_DATE, INVALID_TIMESTAMP)'),
  raw_record STRING NOT NULL OPTIONS(description = 'Full JSON serialized copy of the failed bronze record for audit and replay'),
  batch_id STRING OPTIONS(description = 'Batch load identifier when the record failed validation'),
  load_timestamp DATETIME OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when record was quarantined')
)
OPTIONS (
  description = 'Quarantine table storing invalid, corrupt, or unlinked records rejected during Silver layer transformations'
);
