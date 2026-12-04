"""
src/agents/tools/alert_tools.py
Read-only BigQuery tools for Step 1 (Alert Details) and Activity Basics (Customer Profile & Transactions).
Conforms to Card_Risk_Requirement_Doc_2.pdf specifications with robust defensive exception handling.
"""

import logging
from typing import Dict, Any, List, Optional
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client
from src.core.retry_policy import is_retryable_error

logger = logging.getLogger("card_risk.agents.tools.alert_tools")

# In-memory session cache for repeated customer profile lookups within the same process
_CUSTOMER_SESSION_CACHE: Dict[str, Dict[str, Any]] = {}


def clear_customer_cache():
    """Clears in-memory customer profile cache."""
    global _CUSTOMER_SESSION_CACHE
    _CUSTOMER_SESSION_CACHE.clear()


def get_alert(alert_id: str) -> Dict[str, Any]:
    """
    Retrieves the risk alert details and triggering payment, dispute, or repayment IDs.
    Use as a fallback when prefetched alert facts are unavailable or missing a required detail.

    Args:
        alert_id: The unique alert identifier formatted as ALT-YYYYMM-XXX (e.g. 'ALT-202609-001').

    Returns:
        Dict containing alert metadata: alert_id, customer_id, rule_id, alert_date,
        observed_value, threshold_value, triggering_ids, status.
    """
    try:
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
        params = [bigquery.ScalarQueryParameter("alert_id", "STRING", str(alert_id).strip())]
        rows = client.execute_query(query, parameters=params)
        if not rows:
            return {"error": f"Alert '{alert_id}' not found in card_gold.alerts."}
        return rows[0]
    except Exception as e:
        logger.error(f"Error in get_alert('{alert_id}'): {e}")
        return {"error": f"Failed retrieving alert '{alert_id}': {str(e)}", "retryable": is_retryable_error(e)}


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
    clean_cid = str(customer_id).strip()
    if clean_cid in _CUSTOMER_SESSION_CACHE:
        return _CUSTOMER_SESSION_CACHE[clean_cid]

    try:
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
            cc.date_of_birth,
            cc.phone,
            cc.email,
            cc.address,
            cc.pincode,
            ARRAY_AGG(STRUCT(k.card_id, k.card_number_masked, k.expiry, k.card_status) IGNORE NULLS) AS cards,
            p.avg_daily_spend,
            p.cities_used,
            p.categories_used
        FROM `card_silver.customers` c
        LEFT JOIN `card_silver.customer_contact` cc ON c.customer_id = cc.customer_id
        LEFT JOIN `card_silver.cards` k ON c.customer_id = k.customer_id
        LEFT JOIN `card_gold.customer_profile` p ON c.customer_id = p.customer_id
        WHERE c.customer_id = @customer_id
        GROUP BY c.customer_id, c.full_name, c.home_city, c.occupation, c.monthly_income,
          c.credit_limit, c.customer_since, cc.date_of_birth, cc.phone, cc.email,
          cc.address, cc.pincode, p.avg_daily_spend, p.cities_used, p.categories_used
        LIMIT 1
        """
        params = [bigquery.ScalarQueryParameter("customer_id", "STRING", clean_cid)]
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
        _CUSTOMER_SESSION_CACHE[clean_cid] = profile
        return profile
    except Exception as e:
        logger.error(f"Error in get_customer('{customer_id}'): {e}")
        return {"error": f"Failed retrieving customer '{customer_id}': {str(e)}", "retryable": is_retryable_error(e)}


def _clean_date_param(d_str: Optional[str]) -> Optional[str]:
    if not d_str:
        return None
    cleaned = str(d_str).strip()
    if len(cleaned) >= 10 and (cleaned[4] in ('-', '/')):
        return cleaned[:10].replace('/', '-')
    return cleaned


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
    try:
        client = get_bq_client()
        where_clauses = ["t.customer_id = @customer_id"]
        params = [bigquery.ScalarQueryParameter("customer_id", "STRING", str(customer_id).strip())]

        if from_date:
            d = _clean_date_param(from_date)
            where_clauses.append("DATE(t.txn_timestamp) >= PARSE_DATE('%Y-%m-%d', @from_date)")
            params.append(bigquery.ScalarQueryParameter("from_date", "STRING", d))
        if to_date:
            d = _clean_date_param(to_date)
            where_clauses.append("DATE(t.txn_timestamp) <= PARSE_DATE('%Y-%m-%d', @to_date)")
            params.append(bigquery.ScalarQueryParameter("to_date", "STRING", d))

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
    except Exception as e:
        logger.error(f"Error in get_transactions('{customer_id}'): {e}")
        return [{"error": f"Failed retrieving transactions for '{customer_id}': {str(e)}", "retryable": is_retryable_error(e)}]
