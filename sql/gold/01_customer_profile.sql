-- =====================================================================
-- 01_customer_profile.sql
-- Build baseline customer profile (BR-5)
-- Lineage: Propagates @batch_id and IST load_timestamp
-- Resolves standardized city_code and categories_used
-- =====================================================================

CREATE OR REPLACE TABLE `card_gold.customer_profile` (
  customer_id STRING NOT NULL OPTIONS(description = 'Unique customer cardholder identifier'),
  avg_daily_spend NUMERIC OPTIONS(description = 'Average daily approved transaction spend in INR over July-August baseline period'),
  cities_used ARRAY<STRING> OPTIONS(description = 'Array of distinct standardized 3-letter city codes where customer completed in-store swipes'),
  categories_used ARRAY<STRING> OPTIONS(description = 'Array of distinct merchant categories frequented by customer during baseline'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when profile was generated'),
  PRIMARY KEY (customer_id) NOT ENFORCED
)
OPTIONS (
  description = 'Customer 360 baseline risk profiles built across the 62-day baseline window (July 1 - August 31, 2026)'
);

INSERT INTO `card_gold.customer_profile` (
  customer_id,
  avg_daily_spend,
  cities_used,
  categories_used,
  batch_id,
  load_timestamp
)
WITH time_window AS (
  SELECT
    start_date,
    end_date,
    DATE_DIFF(end_date, start_date, DAY) + 1 AS num_days
  FROM (
    SELECT
      DATE_SUB(DATE '2026-09-01', INTERVAL 2 MONTH) AS start_date,
      DATE_SUB(DATE '2026-09-01', INTERVAL 1 DAY) AS end_date
  )
),
txn AS (
  SELECT
    t.customer_id,
    t.amount,
    t.channel,
    -- Prioritize in-store transaction city, fallback to merchant city
    COALESCE(t.txn_city, m.city) AS city_code,
    m.category
  FROM `card_silver.card_transactions` t
  JOIN `card_silver.merchants` m USING(merchant_id)
  CROSS JOIN time_window w
  WHERE t.status = 'APPROVED'
    AND DATE(t.txn_timestamp) BETWEEN w.start_date AND w.end_date
)
SELECT
  c.customer_id,
  ROUND(CAST(IFNULL(SUM(x.amount), 0) / (SELECT num_days FROM time_window) AS NUMERIC), 2) AS avg_daily_spend,
  ARRAY_AGG(DISTINCT IF(x.channel = 'IN_STORE', x.city_code, NULL) IGNORE NULLS) AS cities_used,
  ARRAY_AGG(DISTINCT x.category IGNORE NULLS) AS categories_used,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM `card_silver.customers` c
LEFT JOIN txn x USING(customer_id)
GROUP BY c.customer_id;
