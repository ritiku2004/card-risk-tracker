"""
src/agents/tools/alert_tools.py
Read-only BigQuery tools for Step 1 (Alert Details) and Activity Basics (Customer Profile & Transactions).
Conforms to Card_Risk_Requirement_Doc_2.pdf specifications.
"""

from typing import Dict, Any, List, Optional
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client


def get_alert(alert_id: str) -> Dict[str, Any]:
    """
    Step 1 Tool: Retrieves the risk alert details and triggering payment, dispute, or repayment IDs.
    MUST be called at the start of every alert investigation.

    Args:
        alert_id: The unique alert identifier formatted as ALT-YYYYMM-XXX (e.g. 'ALT-202609-001').

    Returns:
        Dict containing alert metadata: alert_id, customer_id, rule_id, alert_date,
        observed_value, threshold_value, triggering_ids, status.
    """
    client = get_bq_client()
    query = """
    SELECT 
        alert_id,
        customer_id,
        rule_id,
        alert_date,
        observed_value,
        threshold_value,
        triggering_ids,
        status,
        batch_id,
        load_timestamp
    FROM `card_gold.alerts`
    WHERE alert_id = @alert_id
    LIMIT 1
    """
    params = [bigquery.ScalarQueryParameter("alert_id", "STRING", alert_id.strip())]
    rows = client.execute_query(query, parameters=params)
    if not rows:
        return {"error": f"Alert '{alert_id}' not found in card_gold.alerts."}
    return rows[0]


def get_customer(customer_id: str) -> Dict[str, Any]:
    """
    Basics Tool: Retrieves customer demographic profile, credit limit, baseline spending,
    and historical dispute records with their outcomes.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_1028').

    Returns:
        Dict containing customer profile information, baseline average daily spend,
        cities used, and past dispute history with win/loss outcomes.
    """
    client = get_bq_client()
    # 1. Customer Demographics and Credit Limit
    cust_query = """
    SELECT 
        c.customer_id,
        c.full_name,
        c.home_city,
        c.occupation,
        c.monthly_income,
        c.credit_limit,
        c.customer_since,
        p.avg_daily_spend,
        p.cities_used,
        p.categories_used
    FROM `card_silver.customers` c
    LEFT JOIN `card_gold.customer_profile` p ON c.customer_id = p.customer_id
    WHERE c.customer_id = @customer_id
    LIMIT 1
    """
    params = [bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip())]
    cust_rows = client.execute_query(cust_query, parameters=params)
    if not cust_rows:
        return {"error": f"Customer '{customer_id}' not found in card_silver.customers."}

    profile = cust_rows[0]

    # 2. Historical Disputes
    disputes_query = """
    SELECT 
        dispute_id,
        txn_id,
        dispute_date,
        reason,
        status
    FROM `card_silver.disputes`
    WHERE customer_id = @customer_id
    ORDER BY dispute_date DESC
    LIMIT 10
    """
    disputes = client.execute_query(disputes_query, parameters=params)
    profile["past_disputes"] = disputes
    return profile


def get_transactions(
    customer_id: str,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Basics Tool: Retrieves card payment transactions for the customer with merchant name,
    category, transaction type, channel (IN_STORE/ONLINE), and approval status.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_1028').
        from_date: Optional start date filter in 'YYYY-MM-DD' format.
        to_date: Optional end date filter in 'YYYY-MM-DD' format.

    Returns:
        List of transaction records including txn_id, amount, merchant_name, category,
        channel, txn_city, status, and txn_timestamp.
    """
    client = get_bq_client()
    where_clauses = ["t.customer_id = @customer_id"]
    params = [bigquery.ScalarQueryParameter("customer_id", "STRING", customer_id.strip())]

    if from_date:
        where_clauses.append("DATE(t.txn_timestamp) >= @from_date")
        params.append(bigquery.ScalarQueryParameter("from_date", "DATE", from_date.strip()))
    if to_date:
        where_clauses.append("DATE(t.txn_timestamp) <= @to_date")
        params.append(bigquery.ScalarQueryParameter("to_date", "DATE", to_date.strip()))

    query = f"""
    SELECT 
        t.txn_id,
        t.customer_id,
        t.txn_timestamp,
        t.amount,
        t.merchant_id,
        m.merchant_name,
        m.category,
        m.merchant_type,
        t.channel,
        t.txn_city,
        t.status
    FROM `card_silver.card_transactions` t
    LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id
    WHERE {" AND ".join(where_clauses)}
    ORDER BY t.txn_timestamp ASC
    LIMIT 100
    """
    return client.execute_query(query, parameters=params)
