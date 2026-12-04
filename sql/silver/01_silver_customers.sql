-- =====================================================================
-- 01_silver_customers.sql
-- Ingest, cleanse, deduplicate customers and quarantine rejects (BR-4)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- =====================================================================

-- Ensure batch idempotency in quarantine log
DELETE FROM card_silver.rejected_records WHERE batch_id = @batch_id AND source_table = 'customers';

-- STEP 2: STORE ANY REJECTED CUSTOMER ROWS (BR-4)
-- Rejection Precedence: MISSING_ID -> INVALID_AMOUNT -> INVALID_DATE
INSERT INTO `card_silver.rejected_records` (
  source_table,
  record_key,
  reason,
  raw_record,
  batch_id,
  load_timestamp
)
WITH bronze_deduped AS (
  SELECT 
    *,
    ROW_NUMBER() OVER(
      PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) 
      ORDER BY load_timestamp DESC
    ) AS rn
  FROM `card_bronze.customers`
    WHERE batch_id = @batch_id
),
parsed_dates AS (
  SELECT
    t.*,
    COALESCE(
      SAFE.PARSE_DATE('%Y-%m-%d', TRIM(t.customer_since)),
      SAFE.PARSE_DATE('%d/%m/%Y', TRIM(t.customer_since)),
      SAFE.PARSE_DATE('%d-%b-%Y', TRIM(t.customer_since))
    ) AS parsed_customer_since
  FROM bronze_deduped t
)
SELECT 
  'customers' AS source_table,
  NULLIF(TRIM(customer_id), '') AS record_key,
  CASE 
    WHEN customer_id IS NULL OR TRIM(customer_id) = '' THEN 'MISSING_ID'
    WHEN SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL 
         OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
    WHEN parsed_customer_since IS NULL THEN 'INVALID_DATE'
  END AS reason,
  TO_JSON_STRING(t) AS raw_record,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM parsed_dates t
WHERE rn = 1
  AND (
    customer_id IS NULL 
    OR TRIM(customer_id) = ''
    OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL 
    OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0
    OR parsed_customer_since IS NULL
  );

-- STEP 3: MERGE CLEAN CUSTOMER ROWS
DELETE FROM `card_silver.customers` WHERE batch_id = @batch_id;

MERGE INTO `card_silver.customers` target
USING (
  WITH bronze_deduped AS (
    SELECT
      *,
      ROW_NUMBER() OVER(
        PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID())
        ORDER BY load_timestamp DESC
      ) AS rn
    FROM `card_bronze.customers`
    WHERE batch_id = @batch_id
  ),
  parsed_dates AS (
    SELECT
      t.*,
      COALESCE(
        SAFE.PARSE_DATE('%Y-%m-%d', TRIM(t.customer_since)),
        SAFE.PARSE_DATE('%d/%m/%Y', TRIM(t.customer_since)),
        SAFE.PARSE_DATE('%d-%b-%Y', TRIM(t.customer_since))
      ) AS parsed_customer_since
    FROM bronze_deduped t
  )
  SELECT
    TRIM(t.customer_id) AS customer_id,
    COALESCE(NULLIF(TRIM(t.full_name), ''), 'Unknown Customer') AS full_name,
    COALESCE(cm.city_code, NULLIF(UPPER(TRIM(t.home_city)), ''), 'UNKNOWN') AS home_city,
    NULLIF(TRIM(t.occupation), '') AS occupation,
    SAFE_CAST(REGEXP_REPLACE(TRIM(t.monthly_income), r'[^\d\.]', '') AS NUMERIC) AS monthly_income,
    SAFE_CAST(REGEXP_REPLACE(TRIM(t.credit_limit), r'[^\d\.]', '') AS NUMERIC) AS credit_limit,
    t.parsed_customer_since AS customer_since,
    @batch_id AS batch_id,
    DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata') AS load_timestamp
  FROM parsed_dates t
  LEFT JOIN `card_silver.city_mapping` cm
    ON UPPER(TRIM(t.home_city)) = cm.raw_city_alias
  WHERE t.rn = 1
    AND t.customer_id IS NOT NULL
    AND TRIM(t.customer_id) != ''
    AND SAFE_CAST(REGEXP_REPLACE(TRIM(t.credit_limit), r'[^\d\.]', '') AS NUMERIC) > 0
    AND t.parsed_customer_since IS NOT NULL
) source
ON target.customer_id = source.customer_id
WHEN MATCHED THEN UPDATE SET
  full_name = source.full_name,
  home_city = source.home_city,
  occupation = source.occupation,
  monthly_income = source.monthly_income,
  credit_limit = source.credit_limit,
  customer_since = source.customer_since,
  batch_id = source.batch_id,
  load_timestamp = source.load_timestamp
WHEN NOT MATCHED THEN INSERT (
  customer_id, full_name, home_city, occupation, monthly_income,
  credit_limit, customer_since, batch_id, load_timestamp
)
VALUES (
  source.customer_id, source.full_name, source.home_city, source.occupation,
  source.monthly_income, source.credit_limit, source.customer_since,
  source.batch_id, source.load_timestamp
);
