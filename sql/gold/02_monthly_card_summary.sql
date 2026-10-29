-- =====================================================================
-- 02_monthly_card_summary.sql
-- Build monthly card summary per customer per month (BR-5)
-- Answers: "Is this customer paying back more than they spend?"
-- Lineage: Propagates @batch_id and IST load_timestamp
-- Partitioning & Clustering: Partitioned by summary_month, clustered by customer_id
-- =====================================================================

CREATE OR REPLACE TABLE `card_gold.monthly_card_summary` (
  customer_id STRING NOT NULL OPTIONS(description = 'Customer cardholder identifier, clustered key'),
  summary_month DATE NOT NULL OPTIONS(description = 'Calendar month start date (YYYY-MM-01) used for partition pruning'),
  month STRING NOT NULL OPTIONS(description = 'Formatted calendar month string (YYYY-MM)'),
  total_spend NUMERIC NOT NULL OPTIONS(description = 'Total approved purchase spend in INR during the calendar month'),
  total_repaid NUMERIC NOT NULL OPTIONS(description = 'Total payments and credits applied to the card account during the month'),
  cash_repaid NUMERIC NOT NULL OPTIONS(description = 'Subset of monthly repayments executed via physical CASH deposits'),
  repaid_by_others NUMERIC NOT NULL OPTIONS(description = 'Subset of repayments funded by third-party payers different from cardholder name (AML indicator)'),
  batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
  load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when summary was aggregated'),
  PRIMARY KEY (customer_id, month) NOT ENFORCED
)
PARTITION BY summary_month
CLUSTER BY customer_id
OPTIONS (
  description = 'Monthly financial reconciliation mart evaluating spend vs repayment velocity and third-party AML repayment risks'
);

INSERT INTO `card_gold.monthly_card_summary` (
  customer_id,
  summary_month,
  month,
  total_spend,
  total_repaid,
  cash_repaid,
  repaid_by_others,
  batch_id,
  load_timestamp
)
WITH activity_months AS (
  -- Distinct calendar months from transactions and repayments
  SELECT DISTINCT DATE_TRUNC(DATE(txn_timestamp), MONTH) AS summary_month 
  FROM `card_silver.card_transactions`
  WHERE txn_timestamp IS NOT NULL
  UNION DISTINCT
  SELECT DISTINCT DATE_TRUNC(DATE(paid_at), MONTH) AS summary_month 
  FROM `card_silver.card_repayments`
  WHERE paid_at IS NOT NULL
),
customer_months AS (
  -- Cross join customers with all active months
  SELECT 
    c.customer_id,
    c.full_name,
    m.summary_month,
    FORMAT_DATE('%Y-%m', m.summary_month) AS month
  FROM `card_silver.customers` c
  CROSS JOIN activity_months m
),
monthly_spend AS (
  -- Total approved payment spend per customer per month
  SELECT 
    customer_id,
    DATE_TRUNC(DATE(txn_timestamp), MONTH) AS summary_month,
    ROUND(SUM(amount), 2) AS total_spend
  FROM `card_silver.card_transactions`
  WHERE status = 'APPROVED'
  GROUP BY customer_id, summary_month
),
monthly_repayments AS (
  -- Repayments breakdown per customer per month
  SELECT 
    r.customer_id,
    DATE_TRUNC(DATE(r.paid_at), MONTH) AS summary_month,
    ROUND(SUM(r.amount), 2) AS total_repaid,
    ROUND(SUM(CASE WHEN UPPER(TRIM(r.method)) = 'CASH' THEN r.amount ELSE 0 END), 2) AS cash_repaid,
    ROUND(SUM(
      CASE 
        WHEN r.payer_name IS NULL 
             OR LOWER(TRIM(r.payer_name)) != LOWER(TRIM(c.full_name)) 
        THEN r.amount 
        ELSE 0 
      END
    ), 2) AS repaid_by_others
  FROM `card_silver.card_repayments` r
  JOIN `card_silver.customers` c ON r.customer_id = c.customer_id
  GROUP BY r.customer_id, summary_month
)
SELECT 
  cm.customer_id,
  cm.summary_month,
  cm.month,
  COALESCE(ms.total_spend, 0.0) AS total_spend,
  COALESCE(mr.total_repaid, 0.0) AS total_repaid,
  COALESCE(mr.cash_repaid, 0.0) AS cash_repaid,
  COALESCE(mr.repaid_by_others, 0.0) AS repaid_by_others,
  @batch_id AS batch_id,
  DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
FROM customer_months cm
LEFT JOIN monthly_spend ms 
  ON cm.customer_id = ms.customer_id AND cm.summary_month = ms.summary_month
LEFT JOIN monthly_repayments mr 
  ON cm.customer_id = mr.customer_id AND cm.summary_month = mr.summary_month
WHERE (ms.total_spend > 0 OR mr.total_repaid > 0)
ORDER BY cm.customer_id, cm.summary_month;
