-- =====================================================================
-- 09_silver_customer_contact.sql
-- Deduplicate and validate customer contact records
-- =====================================================================

DELETE FROM `card_silver.rejected_records`
WHERE batch_id = @batch_id AND source_table = 'customer_contact';

INSERT INTO `card_silver.rejected_records` (
  source_table, record_key, reason, raw_record, batch_id, load_timestamp
)
WITH deduped AS (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID())
    ORDER BY load_timestamp DESC
  ) AS rn
  FROM `card_bronze.customer_contact`
  WHERE batch_id = @batch_id
), parsed AS (
  SELECT *,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(date_of_birth)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(date_of_birth)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(date_of_birth))
    ) AS parsed_date_of_birth
  FROM deduped
)
SELECT
  'customer_contact', NULLIF(TRIM(customer_id), ''),
  CASE
    WHEN customer_id IS NULL OR TRIM(customer_id) = '' THEN 'MISSING_ID'
    WHEN parsed_date_of_birth IS NULL THEN 'INVALID_DATE'
  END,
  TO_JSON_STRING(t), @batch_id,
  DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata')
FROM parsed t
WHERE rn = 1
  AND (customer_id IS NULL OR TRIM(customer_id) = ''
       OR parsed_date_of_birth IS NULL);

DELETE FROM `card_silver.customer_contact` WHERE batch_id = @batch_id;

INSERT INTO `card_silver.customer_contact` (
  customer_id, date_of_birth, phone, email, address, pincode, pan_number,
  batch_id, load_timestamp
)
WITH deduped AS (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID())
    ORDER BY load_timestamp DESC
  ) AS rn
  FROM `card_bronze.customer_contact`
  WHERE batch_id = @batch_id
), parsed AS (
  SELECT *,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(date_of_birth)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(date_of_birth)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(date_of_birth))
    ) AS parsed_date_of_birth
  FROM deduped
)
SELECT
  TRIM(customer_id), parsed_date_of_birth,
  NULLIF(TRIM(phone), ''), LOWER(NULLIF(TRIM(email), '')),
  NULLIF(TRIM(address), ''), NULLIF(TRIM(pincode), ''),
  UPPER(NULLIF(TRIM(pan_number), '')),
  @batch_id, DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata')
FROM parsed
WHERE rn = 1
  AND customer_id IS NOT NULL AND TRIM(customer_id) != ''
  AND parsed_date_of_birth IS NOT NULL
  AND EXISTS (SELECT 1 FROM `card_silver.customers` c WHERE c.customer_id = TRIM(customer_id));
