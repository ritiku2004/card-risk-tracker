-- =====================================================================
-- 04_seed_rule_config.sql
-- Seed externalized rule configuration table from declarative settings
-- Lineage: Propagates @batch_id and IST load_timestamp
-- Reads config parameters aligned with config/rule_config.csv (BR-6)
-- =====================================================================

CREATE OR REPLACE TABLE `card_gold.rule_config` (
  rule_id STRING NOT NULL OPTIONS(description = 'Rule code identifier (R1, R2, R3, R4)'),
  parameter STRING NOT NULL OPTIONS(description = 'Configurable parameter name governing risk alert logic'),
  value NUMERIC NOT NULL OPTIONS(description = 'Parameter numeric threshold value'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when threshold was applied'),
  PRIMARY KEY (rule_id, parameter) NOT ENFORCED
)
OPTIONS (
  description = 'Externalized risk and AML rule configuration catalog holding operational parameters and thresholds'
);

INSERT INTO `card_gold.rule_config` (rule_id, parameter, value, batch_id, load_timestamp) VALUES
  ('R1', 'min_day_spend', 50000, @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")),
  ('R1', 'spend_multiple', 3, @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")),
  ('R2', 'max_gap_minutes', 180, @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")),
  ('R3', 'min_disputes', 2, @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")),
  ('R3', 'window_days', 30, @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")),
  ('R4', 'excess_amount', 100000, @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata"));
