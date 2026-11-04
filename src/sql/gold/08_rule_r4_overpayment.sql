-- =====================================================================
-- 08_rule_r4_overpayment.sql
-- Rule 4: Overpaying the card (AML alert) detection view
-- Dynamically matches prior calendar month's total spend
-- =====================================================================

CREATE OR REPLACE VIEW card_gold.v_rule_r4_overpayment AS
WITH cfg AS (
  SELECT MAX(value) AS excess_amount 
  FROM card_gold.rule_config 
  WHERE rule_id = 'R4' AND parameter = 'excess_amount'
),
daily_repay AS (
  SELECT 
    r.customer_id,
    DATE(r.paid_at) AS pay_date,
    SUM(r.amount) AS day_amount,
    STRING_AGG(r.repayment_id, ', ' ORDER BY r.paid_at) AS day_repayment_ids
  FROM card_silver.card_repayments r
  WHERE DATE(r.paid_at) BETWEEN '2026-09-01' AND '2026-09-30'
  GROUP BY r.customer_id, pay_date
),
running_repay AS (
  SELECT 
    d.customer_id,
    d.pay_date AS alert_date,
    SUM(d.day_amount) OVER(
      PARTITION BY d.customer_id 
      ORDER BY d.pay_date 
      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS running_repaid,
    (COALESCE(m.total_spend, 0) + c.excess_amount) AS target_threshold,
    STRING_AGG(d.day_repayment_ids, ', ') OVER(
      PARTITION BY d.customer_id 
      ORDER BY d.pay_date 
      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
    ) AS triggering_ids
  FROM daily_repay d
  -- Dynamically match prior calendar month
  LEFT JOIN card_gold.monthly_card_summary m 
    ON d.customer_id = m.customer_id 
    AND m.month = FORMAT_DATE('%Y-%m', DATE_SUB(d.pay_date, INTERVAL 1 MONTH))
  CROSS JOIN cfg c
),
crossings AS (
  SELECT 
    customer_id,
    'R4' AS rule_id,
    alert_date,
    running_repaid AS observed_value,
    target_threshold AS threshold_value,
    triggering_ids,
    ROW_NUMBER() OVER(PARTITION BY customer_id ORDER BY alert_date ASC) AS rn
  FROM running_repay
  WHERE running_repaid >= target_threshold
)
SELECT 
  customer_id, rule_id, alert_date, observed_value, threshold_value, triggering_ids
FROM crossings
WHERE rn = 1;
