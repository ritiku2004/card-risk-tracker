-- =====================================================================
-- 00_city_reference_tables.sql
-- Description: Dimension and mapping tables for canonical city resolution.
--
-- Architecture:
--   1. card_silver.city_code
--      Master catalog of canonical cities and standardized city codes.
--      Columns: city_code (PK), canonical_city, state, region
--
--   2. card_silver.city_mapping
--      Variant mapping table connecting all raw alias/airport/short codes 
--      to city_code (FK).
--      Columns: raw_city_alias (PK), city_code (FK)
-- =====================================================================

-- ---------------------------------------------------------------------
-- TABLE 1: CITY CODE MASTER TABLE
-- ---------------------------------------------------------------------
CREATE OR REPLACE TABLE `card_silver.city_code` (
  city_code STRING NOT NULL OPTIONS(description = 'Standardized 3-letter city code (e.g. BOM, DEL, BLR)'),
  canonical_city STRING NOT NULL OPTIONS(description = 'Canonical official city name (e.g. Mumbai, Delhi, Bengaluru)'),
  state STRING OPTIONS(description = 'State or Union Territory name (e.g. Maharashtra, Karnataka)'),
  region STRING OPTIONS(description = 'Geographical region in India (e.g. West, North, South, East)'),
  PRIMARY KEY (city_code) NOT ENFORCED
)
OPTIONS (
  description = 'Master dimension table of allowed canonical cities and standard 3-letter city codes'
);

INSERT INTO `card_silver.city_code` (city_code, canonical_city, state, region)
VALUES
  ('BOM', 'Mumbai', 'Maharashtra', 'West'),
  ('DEL', 'Delhi', 'Delhi NCR', 'North'),
  ('BLR', 'Bengaluru', 'Karnataka', 'South'),
  ('MAA', 'Chennai', 'Tamil Nadu', 'South'),
  ('CCU', 'Kolkata', 'West Bengal', 'East'),
  ('HYD', 'Hyderabad', 'Telangana', 'South');

-- ---------------------------------------------------------------------
-- TABLE 2: CITY MAPPING ALIAS TABLE (References city_code)
-- ---------------------------------------------------------------------
CREATE OR REPLACE TABLE `card_silver.city_mapping` (
  raw_city_alias STRING NOT NULL OPTIONS(description = 'Uppercase text variation, legacy spelling, or airport code alias (e.g. BOMBAY, BANGALORE)'),
  city_code STRING NOT NULL OPTIONS(description = 'Foreign key pointing to standard 3-letter city_code in city_code master'),
  PRIMARY KEY (raw_city_alias) NOT ENFORCED,
  FOREIGN KEY (city_code) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
OPTIONS (
  description = 'Maps raw text aliases, airport codes, and spelling variations to canonical city_code'
);

INSERT INTO `card_silver.city_mapping` (raw_city_alias, city_code)
VALUES
  -- Mumbai mappings
  ('MUMBAI', 'BOM'),
  ('BOMBAY', 'BOM'),
  ('BOM', 'BOM'),
  ('MUM', 'BOM'),

  -- Delhi mappings
  ('DELHI', 'DEL'),
  ('NEW DELHI', 'DEL'),
  ('DEL', 'DEL'),

  -- Bengaluru mappings
  ('BENGALURU', 'BLR'),
  ('BANGALORE', 'BLR'),
  ('BLR', 'BLR'),
  ('BANG', 'BLR'),

  -- Chennai mappings
  ('CHENNAI', 'MAA'),
  ('MADRAS', 'MAA'),
  ('MAA', 'MAA'),
  ('CHE', 'MAA'),

  -- Kolkata mappings
  ('KOLKATA', 'CCU'),
  ('CALCUTTA', 'CCU'),
  ('CCU', 'CCU'),
  ('KOL', 'CCU'),
  ('CAL', 'CCU'),

  -- Hyderabad mappings
  ('HYDERABAD', 'HYD'),
  ('SECUNDERABAD', 'HYD'),
  ('HYD', 'HYD'),
  ('SEC', 'HYD');
