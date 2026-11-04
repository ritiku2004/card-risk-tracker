-- =====================================================================
-- 03_merchant_fraud_links.sql
-- Build merchant fraud links summary (BR-5)
-- Optimized pre-aggregated joins to eliminate Cartesian explosion
-- Lineage: Propagates @batch_id and IST load_timestamp
-- Resolves standardized city_code directly from card_silver.merchants
-- =====================================================================

CREATE OR REPLACE TABLE `card_gold.merchant_fraud_links` (
  merchant_id STRING NOT NULL OPTIONS(description = 'Unique merchant identifier under investigation'),
  merchant_name STRING NOT NULL OPTIONS(description = 'Cleaned merchant trade name'),
  category STRING NOT NULL OPTIONS(description = 'Merchant business category'),
  city STRING NOT NULL OPTIONS(description = 'Standardized 3-letter city code where merchant operates, foreign key to city_code'),
  cards_used INT64 NOT NULL OPTIONS(description = 'Count of distinct non-disputed cardholders making in-store purchases at merchant'),
  cards_later_defrauded INT64 NOT NULL OPTIONS(description = 'Count of distinct cards defrauded within 1-30 days following an in-store swipe at merchant (compromise indicator)'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when fraud correlation was generated'),
  PRIMARY KEY (merchant_id) NOT ENFORCED,
  FOREIGN KEY (city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
)
OPTIONS (
  description = 'Merchant common point of compromise (CPP) mart detecting cards defrauded within 30 days of legitimate physical store visits'
);

INSERT INTO `card_gold.merchant_fraud_links` (
  merchant_id,
  merchant_name,
  category,
  city,
  cards_used,
  cards_later_defrauded,
  batch_id,
  load_timestamp
)
WITH non_disputed_visits AS (
  -- Approved transactions that were NOT disputed
  SELECT DISTINCT
    t.merchant_id,
    t.customer_id,
    DATE(t.txn_timestamp) AS visit_date
  FROM `card_silver.card_transactions` t
  LEFT JOIN `card_silver.disputes` d ON t.txn_id = d.txn_id
  WHERE t.channel = 'IN_STORE'
    AND t.status = 'APPROVED'
    AND d.dispute_id IS NULL
),
confirmed_fraud AS (
  -- Disputes confirmed as fraud
  SELECT 
    customer_id,
    dispute_date
  FROM `card_silver.disputes`
  WHERE status = 'CONFIRMED_FRAUD'
),
defrauded_links AS (
  -- Cards that had confirmed fraud within 1-30 days after the in-store visit
  SELECT DISTINCT
    v.merchant_id,
    v.customer_id
  FROM non_disputed_visits v
  INNER JOIN confirmed_fraud f 
    ON v.customer_id = f.customer_id
    AND f.dispute_date > v.visit_date
    AND DATE_DIFF(f.dispute_date, v.visit_date, DAY) <= 30
),
agg_cards_used AS (
  SELECT 
    merchant_id,
    COUNT(DISTINCT customer_id) AS cards_used
  FROM non_disputed_visits
  GROUP BY merchant_id
),
agg_defrauded AS (
  SELECT 
    merchant_id,
    COUNT(DISTINCT customer_id) AS cards_later_defrauded
  FROM defrauded_links
  GROUP BY merchant_id
)
SELECT 
  m.merchant_id,
  m.merchant_name,
  m.category,
  m.city,
  COALESCE(u.cards_used, 0) AS cards_used,
  COALESCE(d.cards_later_defrauded, 0) AS cards_later_defrauded,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM `card_silver.merchants` m
LEFT JOIN agg_cards_used u ON m.merchant_id = u.merchant_id
LEFT JOIN agg_defrauded d ON m.merchant_id = d.merchant_id
ORDER BY cards_later_defrauded DESC, cards_used DESC;
