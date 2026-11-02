"""
src/agents/tools/lead_tools.py
Read-only BigQuery tools for autonomous investigation leads:
- Lead A: get_merchant (merchant details & customer visit history)
- Lead B: get_account_events (security/credential events, lost cards)
- Lead C: get_common_point (merchants used in prior 30 days & fraud links)
- Lead D: get_repayments (repayment methods, payers, monthly summary)
Conforms strictly to Card_Risk_Requirement_Doc_2.pdf.
"""

from typing import Dict, Any, List, Optional
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client


def get_merchant(merchant_id: str, customer_id: str) -> Dict[str, Any]:
    """
    Lead A Tool: Retrieves merchant details plus this specific customer's historical visits
    there (visit count, first seen date, last seen date).
    Follow when investigating an unfamiliar, disputed, or high-spend merchant.

    Args:
        merchant_id: Unique merchant identifier (e.g. 'M_1029').
        customer_id: The cardholder customer identifier (e.g. 'C_8842').

    Returns:
        Dict containing merchant metadata and customer visit history.
    """
    client = get_bq_client()
    query = """
    WITH customer_visits AS (
        SELECT 
            COUNT(*) AS visit_count,
            MIN(DATE(txn_timestamp)) AS first_seen,
            MAX(DATE(txn_timestamp)) AS last_seen
        FROM `card_silver.card_transactions`
        WHERE merchant_id = @merchant_id 
          AND customer_id = @customer_id 
          AND status = 'APPROVED'
    )
    SELECT 
        m.merchant_id,
        m.merchant_name,
        m.category,
        m.merchant_type,
        m.city,
        m.onboarded_date,
        COALESCE(cv.visit_count, 0) AS customer_visit_count,
        cv.first_seen AS customer_first_visit,
        cv.last_seen AS customer_last_visit
    FROM `card_silver.merchants` m
    LEFT JOIN customer_visits cv ON 1=1
    WHERE m.merchant_id = @merchant_id
    LIMIT 1
    """
    params = [
        bigquery.ScalarQueryParameter("merchant_id", "STRING", merchant_id.strip()),
        bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip()),
    ]
    rows = client.execute_query(query, parameters=params)
    if not rows:
        return {"error": f"Merchant '{merchant_id}' not found in card_silver.merchants."}
    return rows[0]


def get_account_events(
    customer_id: str,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Lead B Tool: Retrieves account security and credential changes, including mobile number
    updates, address modifications, device changes, and lost card reports.
    Follow when spend differs from normal profile, or prior to a dispute.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_8842').
        from_date: Optional start date filter in 'YYYY-MM-DD' format.
        to_date: Optional end date filter in 'YYYY-MM-DD' format.

    Returns:
        List of account event records with event_id, event_time, and event_type.
    """
    client = get_bq_client()
    where_clauses = ["customer_id = @customer_id"]
    params = [bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip())]

    if from_date:
        where_clauses.append("DATE(event_time) >= @from_date")
        params.append(bigquery.ScalarQueryParameter("from_date", "DATE", from_date.strip()))
    if to_date:
        where_clauses.append("DATE(event_time) <= @to_date")
        params.append(bigquery.ScalarQueryParameter("to_date", "DATE", to_date.strip()))

    query = f"""
    SELECT 
        event_id,
        customer_id,
        event_time,
        event_type
    FROM `card_silver.account_events`
    WHERE {" AND ".join(where_clauses)}
    ORDER BY event_time DESC
    LIMIT 20
    """
    return client.execute_query(query, parameters=params)


def get_common_point(customer_id: str, before_date: str) -> List[Dict[str, Any]]:
    """
    Lead C Tool: Common Point of Compromise (CPP) analyzer. Retrieves physical shops used
    by the cardholder in the 30 days prior to before_date, joined with merchant_fraud_links
    compromise counts.
    Follow when investigating store payments in cities the customer doesn't usually visit,
    or potential cloned card velocity.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_8842').
        before_date: The alert or suspicious transaction date in 'YYYY-MM-DD' format.

    Returns:
        List of shops frequented in the 30 days prior with cards_used and cards_later_defrauded.
    """
    client = get_bq_client()
    query = """
    WITH prior_visits AS (
        SELECT DISTINCT
            t.merchant_id,
            DATE(t.txn_timestamp) AS visit_date
        FROM `card_silver.card_transactions` t
        WHERE t.customer_id = @customer_id
          AND t.channel = 'IN_STORE'
          AND DATE(t.txn_timestamp) BETWEEN DATE_SUB(PARSE_DATE('%Y-%m-%d', @before_date), INTERVAL 30 DAY) 
                                        AND PARSE_DATE('%Y-%m-%d', @before_date)
    )
    SELECT 
        pv.merchant_id,
        pv.visit_date,
        m.merchant_name,
        m.category,
        m.city,
        COALESCE(fl.cards_used, 0) AS cards_used,
        COALESCE(fl.cards_later_defrauded, 0) AS cards_later_defrauded,
        CASE 
            WHEN COALESCE(fl.cards_later_defrauded, 0) >= 3 THEN 'HIGH_FRAUD_POINT'
            WHEN COALESCE(fl.cards_later_defrauded, 0) > 0 THEN 'SUSPECTED_POINT'
            ELSE 'CLEAN'
        END AS compromise_risk
    FROM prior_visits pv
    JOIN `card_silver.merchants` m ON pv.merchant_id = m.merchant_id
    LEFT JOIN `card_gold.merchant_fraud_links` fl ON pv.merchant_id = fl.merchant_id
    ORDER BY cards_later_defrauded DESC, pv.visit_date DESC
    LIMIT 20
    """
    params = [
        bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip()),
        bigquery.ScalarQueryParameter("before_date", "STRING", before_date.strip()),
    ]
    return client.execute_query(query, parameters=params)


def get_repayments(
    customer_id: str,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Lead D Tool: Money Trail analyzer. Retrieves card repayment transactions with method
    (CASH/TRANSFER), payer name, plus the customer's monthly_card_summary (spend vs repaid).
    Follow when investigating large, unusual, or structured repayments, and R4 overpayment alerts.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_8842').
        from_date: Optional start date filter in 'YYYY-MM-DD' format.
        to_date: Optional end date filter in 'YYYY-MM-DD' format.

    Returns:
        Dict with repayments list and monthly summary reconciliation records.
    """
    client = get_bq_client()

    # 1. Repayment Transactions
    where_clauses = ["customer_id = @customer_id"]
    params = [bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip())]

    if from_date:
        where_clauses.append("DATE(paid_at) >= @from_date")
        params.append(bigquery.ScalarQueryParameter("from_date", "DATE", from_date.strip()))
    if to_date:
        where_clauses.append("DATE(paid_at) <= @to_date")
        params.append(bigquery.ScalarQueryParameter("to_date", "DATE", to_date.strip()))

    repay_query = f"""
    SELECT 
        repayment_id,
        customer_id,
        paid_at,
        amount,
        method,
        payer_name
    FROM `card_silver.card_repayments`
    WHERE {" AND ".join(where_clauses)}
    ORDER BY paid_at ASC
    LIMIT 50
    """
    repayments = client.execute_query(repay_query, parameters=params)

    # 2. Monthly Summary Mart
    summary_query = """
    SELECT 
        month,
        total_spend,
        total_repaid,
        cash_repaid,
        repaid_by_others
    FROM `card_gold.monthly_card_summary`
    WHERE customer_id = @customer_id
    ORDER BY summary_month ASC
    LIMIT 12
    """
    summary = client.execute_query(summary_query, parameters=[bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip())])

    return {
        "customer_id": customer_id,
        "repayments": repayments,
        "monthly_summary": summary,
    }
