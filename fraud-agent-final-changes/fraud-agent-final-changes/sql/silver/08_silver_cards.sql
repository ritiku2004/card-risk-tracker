-- =====================================================================
-- 08_silver_cards.sql
-- Deduplicate and validate card records
-- =====================================================================

DELETE FROM `card_silver.rejected_records`
WHERE batch_id = @batch_id AND source_table = 'cards';

INSERT INTO `card_silver.rejected_records` (
  source_table, record_key, reason, raw_record, batch_id, load_timestamp
)
WITH deduped AS (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY COALESCE(NULLIF(TRIM(card_id), ''), GENERATE_UUID())
    ORDER BY load_timestamp DESC
  ) AS rn
  FROM `card_bronze.cards`
  WHERE batch_id = @batch_id
), parsed AS (
  SELECT *,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(issued_date)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(issued_date)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(issued_date))
    ) AS parsed_issued_date
  FROM deduped
)
SELECT
  'cards', NULLIF(TRIM(card_id), ''),
  CASE
    WHEN card_id IS NULL OR TRIM(card_id) = '' THEN 'MISSING_ID'
    WHEN customer_id IS NULL OR TRIM(customer_id) = '' THEN 'MISSING_ID'
    WHEN parsed_issued_date IS NULL THEN 'INVALID_DATE'
  END,
  TO_JSON_STRING(t), @batch_id,
  DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata')
FROM parsed t
WHERE rn = 1
  AND (card_id IS NULL OR TRIM(card_id) = ''
       OR customer_id IS NULL OR TRIM(customer_id) = ''
       OR parsed_issued_date IS NULL);

DELETE FROM `card_silver.cards` WHERE batch_id = @batch_id;

INSERT INTO `card_silver.cards` (
  card_id, customer_id, card_number_masked, expiry, card_status,
  issued_date, batch_id, load_timestamp
)
WITH deduped AS (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY COALESCE(NULLIF(TRIM(card_id), ''), GENERATE_UUID())
    ORDER BY load_timestamp DESC
  ) AS rn
  FROM `card_bronze.cards`
  WHERE batch_id = @batch_id
), parsed AS (
  SELECT *,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(issued_date)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(issued_date)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(issued_date))
    ) AS parsed_issued_date
  FROM deduped
)
SELECT
  TRIM(card_id),
  TRIM(customer_id),
  CONCAT('****', RIGHT(REGEXP_REPLACE(TRIM(card_number), r'\s', ''), 4)),
  NULLIF(TRIM(expiry), ''),
  UPPER(TRIM(card_status)),
  parsed_issued_date,
  @batch_id,
  DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata')
FROM parsed
WHERE rn = 1
  AND card_id IS NOT NULL AND TRIM(card_id) != ''
  AND customer_id IS NOT NULL AND TRIM(customer_id) != ''
  AND parsed_issued_date IS NOT NULL
  AND EXISTS (SELECT 1 FROM `card_silver.customers` c WHERE c.customer_id = TRIM(customer_id));
