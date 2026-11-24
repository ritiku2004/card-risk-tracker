-- =====================================================================
-- Canonical Silver table definitions
-- =====================================================================

CREATE TABLE IF NOT EXISTS `card_silver.rejected_records` (
  source_table STRING NOT NULL OPTIONS(description = 'Source entity name that generated the rejection'),
  record_key STRING OPTIONS(description = 'Entity primary key value or NULL if missing'),
  reason STRING NOT NULL OPTIONS(description = 'Validation rejection reason'),
  raw_record STRING NOT NULL OPTIONS(description = 'JSON serialized rejected Bronze record'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Quarantine timestamp in Indian Standard Time')
)
OPTIONS(description = 'Invalid or unlinked records quarantined during Silver transformations');

CREATE TABLE IF NOT EXISTS `card_silver.customers` (
  customer_id STRING NOT NULL OPTIONS(description = 'Standardized customer identifier'),
  full_name STRING NOT NULL OPTIONS(description = 'Cleaned customer full name'),
  home_city STRING NOT NULL OPTIONS(description = 'Standardized city code'),
  occupation STRING OPTIONS(description = 'Customer occupation'),
  monthly_income NUMERIC OPTIONS(description = 'Monthly income in INR'),
  credit_limit NUMERIC NOT NULL OPTIONS(description = 'Credit limit in INR'),
  customer_since DATE NOT NULL OPTIONS(description = 'Customer relationship start date'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (customer_id) NOT ENFORCED,
  FOREIGN KEY (home_city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
OPTIONS(description = 'Clean, deduplicated customer dimension');

CREATE TABLE IF NOT EXISTS `card_silver.merchants` (
  merchant_id STRING NOT NULL OPTIONS(description = 'Standardized merchant identifier'),
  merchant_name STRING NOT NULL OPTIONS(description = 'Cleaned merchant name'),
  category STRING NOT NULL OPTIONS(description = 'Merchant category'),
  merchant_type STRING NOT NULL OPTIONS(description = 'Merchant operating type'),
  city STRING NOT NULL OPTIONS(description = 'Standardized city code'),
  onboarded_date DATE NOT NULL OPTIONS(description = 'Merchant onboarding date'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (merchant_id) NOT ENFORCED,
  FOREIGN KEY (city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
OPTIONS(description = 'Clean, deduplicated merchant dimension');

CREATE TABLE IF NOT EXISTS `card_silver.card_transactions` (
  txn_id STRING NOT NULL OPTIONS(description = 'Unique transaction identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Customer identifier'),
  txn_timestamp DATETIME NOT NULL OPTIONS(description = 'Transaction timestamp in IST'),
  amount NUMERIC NOT NULL OPTIONS(description = 'Positive transaction amount'),
  merchant_id STRING NOT NULL OPTIONS(description = 'Merchant identifier'),
  channel STRING NOT NULL OPTIONS(description = 'Normalized transaction channel'),
  txn_city STRING NOT NULL OPTIONS(description = 'Standardized transaction city code'),
  status STRING NOT NULL OPTIONS(description = 'Normalized authorization status'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (txn_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (merchant_id) REFERENCES `card_silver.merchants`(merchant_id) NOT ENFORCED,
  FOREIGN KEY (txn_city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
PARTITION BY DATE(txn_timestamp)
CLUSTER BY customer_id, merchant_id
OPTIONS(description = 'Clean, deduplicated, validated card transactions');

CREATE TABLE IF NOT EXISTS `card_silver.card_repayments` (
  repayment_id STRING NOT NULL OPTIONS(description = 'Unique repayment identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Customer identifier'),
  paid_at DATETIME NOT NULL OPTIONS(description = 'Repayment timestamp in IST'),
  amount NUMERIC NOT NULL OPTIONS(description = 'Positive repayment amount'),
  method STRING NOT NULL OPTIONS(description = 'Normalized repayment method'),
  payer_name STRING NOT NULL OPTIONS(description = 'Payer name'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (repayment_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
)
PARTITION BY DATE(paid_at)
CLUSTER BY customer_id
OPTIONS(description = 'Clean, deduplicated card repayments');

CREATE TABLE IF NOT EXISTS `card_silver.disputes` (
  dispute_id STRING NOT NULL OPTIONS(description = 'Unique dispute identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Customer identifier'),
  txn_id STRING NOT NULL OPTIONS(description = 'Disputed transaction identifier'),
  dispute_date DATE NOT NULL OPTIONS(description = 'Dispute filing date'),
  reason STRING NOT NULL OPTIONS(description = 'Normalized dispute reason'),
  status STRING NOT NULL OPTIONS(description = 'Normalized dispute status'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (dispute_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
  FOREIGN KEY (txn_id) REFERENCES `card_silver.card_transactions`(txn_id) NOT ENFORCED
)
OPTIONS(description = 'Clean, deduplicated customer disputes');

CREATE TABLE IF NOT EXISTS `card_silver.account_events` (
  event_id STRING NOT NULL OPTIONS(description = 'Unique account event identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Customer identifier'),
  event_time DATETIME NOT NULL OPTIONS(description = 'Event timestamp in IST'),
  event_type STRING NOT NULL OPTIONS(description = 'Normalized account event type'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (event_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
)
OPTIONS(description = 'Clean, deduplicated account lifecycle events');

CREATE TABLE IF NOT EXISTS `card_silver.notes` (
  note_id STRING NOT NULL OPTIONS(description = 'Parsed note identifier'),
  customer_id STRING OPTIONS(description = 'Referenced customer identifier'),
  merchant_id STRING OPTIONS(description = 'Referenced merchant identifier'),
  note_date DATE NOT NULL OPTIONS(description = 'Parsed note date'),
  note_type STRING OPTIONS(description = 'Normalized note type'),
  note_text STRING NOT NULL OPTIONS(description = 'Unstructured note text'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (note_id) NOT ENFORCED
)
OPTIONS(description = 'Structured customer support and dispute notes');

CREATE TABLE IF NOT EXISTS `card_silver.cards` (
  card_id STRING NOT NULL OPTIONS(description = 'Unique standardized card identifier'),
  customer_id STRING NOT NULL OPTIONS(description = 'Cardholder customer identifier'),
  card_number_masked STRING NOT NULL OPTIONS(description = 'Masked card number showing only final four digits'),
  expiry STRING OPTIONS(description = 'Card expiry month and year'),
  card_status STRING NOT NULL OPTIONS(description = 'Normalized card lifecycle status'),
  issued_date DATE NOT NULL OPTIONS(description = 'Card issuance date'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (card_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
)
OPTIONS(description = 'Clean card dimension with masked card numbers');

CREATE TABLE IF NOT EXISTS `card_silver.customer_contact` (
  customer_id STRING NOT NULL OPTIONS(description = 'Customer identifier'),
  date_of_birth DATE NOT NULL OPTIONS(description = 'Customer date of birth'),
  phone STRING OPTIONS(description = 'Customer phone number'),
  email STRING OPTIONS(description = 'Customer email address'),
  address STRING OPTIONS(description = 'Customer postal address'),
  pincode STRING OPTIONS(description = 'Customer postal code'),
  pan_number STRING OPTIONS(description = 'Sensitive PAN identifier for internal use'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Silver processing timestamp'),
  PRIMARY KEY (customer_id) NOT ENFORCED,
  FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
)
OPTIONS(description = 'Clean customer contact and identity records');
