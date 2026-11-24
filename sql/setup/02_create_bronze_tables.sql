-- =====================================================================
-- Canonical Bronze table definitions
-- Executed by BronzeIngestionService; keeps pipeline DDL out of Python.
-- =====================================================================

CREATE TABLE IF NOT EXISTS `card_bronze.customers` (
  customer_id STRING OPTIONS(description = 'Raw customer identifier from source file'),
  full_name STRING OPTIONS(description = 'Raw customer full name as ingested'),
  home_city STRING OPTIONS(description = 'Raw customer home city name or alias'),
  occupation STRING OPTIONS(description = 'Raw customer occupation or profession'),
  monthly_income STRING OPTIONS(description = 'Raw unparsed monthly income string'),
  credit_limit STRING OPTIONS(description = 'Raw unparsed assigned card credit limit'),
  customer_since STRING OPTIONS(description = 'Raw date customer relationship started'),
  source_file STRING OPTIONS(description = 'Name of source CSV file in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw customer records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.merchants` (
  merchant_id STRING OPTIONS(description = 'Raw merchant identifier'),
  merchant_name STRING OPTIONS(description = 'Raw merchant name'),
  category STRING OPTIONS(description = 'Raw merchant category'),
  merchant_type STRING OPTIONS(description = 'Raw merchant operating type'),
  city STRING OPTIONS(description = 'Raw merchant city'),
  onboarded_date STRING OPTIONS(description = 'Raw merchant onboarding date'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw merchant records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.card_transactions` (
  txn_id STRING OPTIONS(description = 'Raw transaction identifier'),
  customer_id STRING OPTIONS(description = 'Raw customer identifier'),
  txn_timestamp STRING OPTIONS(description = 'Raw transaction timestamp'),
  amount STRING OPTIONS(description = 'Raw transaction amount'),
  merchant_id STRING OPTIONS(description = 'Raw merchant identifier'),
  channel STRING OPTIONS(description = 'Raw transaction channel'),
  txn_city STRING OPTIONS(description = 'Raw transaction city'),
  status STRING OPTIONS(description = 'Raw transaction status'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw card transaction records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.card_repayments` (
  repayment_id STRING OPTIONS(description = 'Raw repayment identifier'),
  customer_id STRING OPTIONS(description = 'Raw customer identifier'),
  paid_at STRING OPTIONS(description = 'Raw repayment timestamp'),
  amount STRING OPTIONS(description = 'Raw repayment amount'),
  method STRING OPTIONS(description = 'Raw repayment method'),
  payer_name STRING OPTIONS(description = 'Raw payer name'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw card repayment records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.disputes` (
  dispute_id STRING OPTIONS(description = 'Raw dispute identifier'),
  customer_id STRING OPTIONS(description = 'Raw customer identifier'),
  txn_id STRING OPTIONS(description = 'Raw transaction identifier'),
  dispute_date STRING OPTIONS(description = 'Raw dispute date'),
  reason STRING OPTIONS(description = 'Raw dispute reason'),
  status STRING OPTIONS(description = 'Raw dispute status'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw dispute records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.account_events` (
  event_id STRING OPTIONS(description = 'Raw account event identifier'),
  customer_id STRING OPTIONS(description = 'Raw customer identifier'),
  event_time STRING OPTIONS(description = 'Raw account event timestamp'),
  event_type STRING OPTIONS(description = 'Raw account event type'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw account event records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.notes_raw` (
  file_name STRING OPTIONS(description = 'Base name of the raw note file'),
  raw_text STRING OPTIONS(description = 'Unparsed note text'),
  source_file STRING OPTIONS(description = 'Source path or file pattern in Cloud Storage'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw unstructured customer support and dispute notes');

CREATE TABLE IF NOT EXISTS `card_bronze.cards` (
  card_id STRING OPTIONS(description = 'Raw card identifier'),
  customer_id STRING OPTIONS(description = 'Raw customer identifier'),
  card_number STRING OPTIONS(description = 'Raw full card number from source'),
  expiry STRING OPTIONS(description = 'Raw card expiry value'),
  cvv STRING OPTIONS(description = 'Raw CVV value; restricted internal Bronze data'),
  card_status STRING OPTIONS(description = 'Raw card lifecycle status'),
  issued_date STRING OPTIONS(description = 'Raw card issuance date'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw card records with source provenance');

CREATE TABLE IF NOT EXISTS `card_bronze.customer_contact` (
  customer_id STRING OPTIONS(description = 'Raw customer identifier'),
  date_of_birth STRING OPTIONS(description = 'Raw date of birth'),
  phone STRING OPTIONS(description = 'Raw customer phone number'),
  email STRING OPTIONS(description = 'Raw customer email address'),
  address STRING OPTIONS(description = 'Raw customer address'),
  pincode STRING OPTIONS(description = 'Raw postal code'),
  pan_number STRING OPTIONS(description = 'Raw PAN identifier'),
  source_file STRING OPTIONS(description = 'Name of source CSV file'),
  batch_id STRING OPTIONS(description = 'Batch load identifier'),
  load_timestamp DATETIME OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
)
OPTIONS(description = 'Raw customer contact and identity records with source provenance');
