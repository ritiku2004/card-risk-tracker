-- =====================================================================
-- 00_create_datasets.sql
-- Create Bronze, Silver, and Gold datasets in BigQuery
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS `card_bronze`
OPTIONS (
  description = 'Bronze raw layer: Untouched backup of raw CSVs and notes with load metadata'
);

CREATE SCHEMA IF NOT EXISTS `card_silver`
OPTIONS (
  description = 'Silver clean layer: Deduplicated, typed, normalized tables and rejected records'
);

CREATE SCHEMA IF NOT EXISTS `card_gold`
OPTIONS (
  description = 'Gold analytics & alerts layer: Business summaries, DQ reports, and rule alerts'
);