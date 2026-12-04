"""
src/agents/tools/lead_tools.py
Read-only BigQuery tools for autonomous investigation leads:
- Lead A: get_merchant (merchant details & customer visit history)
- Lead B: get_account_events (security/credential events, lost cards)
- Lead C: get_common_point (merchants used in prior 30 days & fraud links)
- Lead D: get_repayments (repayment methods, payers, monthly summary)
Conforms strictly to Card_Risk_Requirement_Doc_2.pdf with robust defensive exception handling.
"""

import logging
from typing import Dict, Any, List, Optional, Tuple
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client
from src.core.retry_policy import is_retryable_error

logger = logging.getLogger("card_risk.agents.tools.lead_tools")

# In-memory session cache for repeated merchant history lookups
_MERCHANT_SESSION_CACHE: Dict[Tuple[str, str], Dict[str, Any]] = {}


def clear_merchant_cache():
    """Clears in-memory merchant cache."""
    global _MERCHANT_SESSION_CACHE
    _MERCHANT_SESSION_CACHE.clear()


def _clean_date_param(d_str: Optional[str]) -> Optional[str]:
    if not d_str:
        return None
    cleaned = str(d_str).strip()
    if len(cleaned) >= 10 and (cleaned[4] in ('-', '/')):
        return cleaned[:10].replace('/', '-')
    return cleaned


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
    clean_mid = str(merchant_id).strip()
    clean_cid = str(customer_id).strip()
    cache_key = (clean_mid, clean_cid)
    if cache_key in _MERCHANT_SESSION_CACHE:
        return _MERCHANT_SESSION_CACHE[cache_key]

    try:
        client = get_bq_client()
        # Optimization: Match BigQuery clustering order (customer_id, merchant_id) in WHERE filter
        query = """
        WITH customer_visits AS (
            SELECT 
                COUNT(1) AS visit_count,
                MIN(DATE(txn_timestamp)) AS first_seen,
                MAX(DATE(txn_timestamp)) AS last_seen
            FROM `card_silver.card_transactions`
            WHERE customer_id = @customer_id 
              AND merchant_id = @merchant_id 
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
        CROSS JOIN customer_visits cv
        WHERE m.merchant_id = @merchant_id
        LIMIT 1
        """
        params = [
            bigquery.ScalarQueryParameter("merchant_id", "STRING", str(merchant_id).strip()),
            bigquery.ScalarQueryParameter("customer_id", "STRING", str(customer_id).strip()),
        ]
        rows = client.execute_query(query, parameters=params)
        if not rows:
            return {"error": f"Merchant '{merchant_id}' not found in card_silver.merchants."}
        _MERCHANT_SESSION_CACHE[cache_key] = rows[0]
        return rows[0]
    except Exception as e:
        logger.error(f"Error in get_merchant('{merchant_id}', '{customer_id}'): {e}")
        return {"error": f"Failed retrieving merchant '{merchant_id}': {str(e)}", "retryable": is_retryable_error(e)}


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
    try:
        client = get_bq_client()
        where_clauses = ["customer_id = @customer_id"]
        params = [bigquery.ScalarQueryParameter("customer_id", "STRING", str(customer_id).strip())]

        if from_date:
            d = _clean_date_param(from_date)
            where_clauses.append("DATE(event_time) >= PARSE_DATE('%Y-%m-%d', @from_date)")
            params.append(bigquery.ScalarQueryParameter("from_date", "STRING", d))
        if to_date:
            d = _clean_date_param(to_date)
            where_clauses.append("DATE(event_time) <= PARSE_DATE('%Y-%m-%d', @to_date)")
            params.append(bigquery.ScalarQueryParameter("to_date", "STRING", d))

        query = f"""
        SELECT 
            event_id,
            customer_id,
            event_time,
            event_type
        FROM `card_silver.account_events`
        WHERE {" AND ".join(where_clauses)}
        ORDER BY event_time ASC
        LIMIT 50
        """
        return client.execute_query(query, parameters=params)
    except Exception as e:
        logger.error(f"Error in get_account_events('{customer_id}'): {e}")
        return [{"error": f"Failed retrieving account events for '{customer_id}': {str(e)}", "retryable": is_retryable_error(e)}]


def get_common_point(
    customer_id: str,
    before_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Lead C Tool: Finds all shops/merchants visited by the cardholder in the 30 days prior
    to a given date, joined with card_gold.merchant_fraud_links to detect compromised points of sale.
    Follow when checking travel fraud or transactions in cities not usually visited.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_8842').
        before_date: Optional cutoff date 'YYYY-MM-DD' to check past 30 days.

    Returns:
        List of merchants visited in prior 30 days with fraud link indicators.
    """
    try:
        client = get_bq_client()
        # Optimization: Remove redundant DISTINCT in GROUP BY CTE, use COUNT(1), and bind cutoff_date parameter
        date_expr = "PARSE_DATE('%Y-%m-%d', @before_date)" if before_date else "CURRENT_DATE()"
        params = [bigquery.ScalarQueryParameter("customer_id", "STRING", str(customer_id).strip())]
        if before_date:
            d = _clean_date_param(before_date)
            params.append(bigquery.ScalarQueryParameter("before_date", "STRING", d))

        query = f"""
        WITH recent_merchants AS (
            SELECT 
                t.merchant_id,
                MAX(t.txn_timestamp) AS last_txn_at,
                COUNT(1) AS txns_in_window
            FROM `card_silver.card_transactions` t
            WHERE t.customer_id = @customer_id
              AND DATE(t.txn_timestamp) BETWEEN DATE_SUB({date_expr}, INTERVAL 30 DAY) AND {date_expr}
              AND t.status = 'APPROVED'
            GROUP BY t.merchant_id
        )
        SELECT 
            rm.merchant_id,
            m.merchant_name,
            m.category,
            m.city,
            rm.last_txn_at,
            rm.txns_in_window,
            COALESCE(fl.cards_used, 0) AS cards_used,
            COALESCE(fl.cards_later_defrauded, 0) AS cards_later_defrauded,
            COALESCE(fl.cards_later_defrauded, 0) > 0 AS is_compromised_point
        FROM recent_merchants rm
        JOIN `card_silver.merchants` m ON rm.merchant_id = m.merchant_id
        LEFT JOIN `card_gold.merchant_fraud_links` fl ON rm.merchant_id = fl.merchant_id
        ORDER BY is_compromised_point DESC, rm.last_txn_at DESC
        LIMIT 20
        """
        return client.execute_query(query, parameters=params)
    except Exception as e:
        logger.error(f"Error in get_common_point('{customer_id}'): {e}")
        return [{"error": f"Failed retrieving common point data for '{customer_id}': {str(e)}", "retryable": is_retryable_error(e)}]


def get_repayments(
    customer_id: str,
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Lead D Tool: Retrieves customer card repayments (amount, method, payer_name),
    joined with monthly statement summaries from card_gold.monthly_card_summary.
    Follow when investigating credit balance overpayments, structured cash deposits, or money laundering.

    Args:
        customer_id: Unique cardholder customer identifier (e.g. 'C_8842').
        from_date: Optional start date filter in 'YYYY-MM-DD' format.
        to_date: Optional end date filter in 'YYYY-MM-DD' format.

    Returns:
        Dict containing repayments list and recent monthly summaries.
    """
    try:
        client = get_bq_client()
        where_clauses = ["r.customer_id = @customer_id"]
        params = [bigquery.ScalarQueryParameter("customer_id", "STRING", str(customer_id).strip())]

        if from_date:
            d = _clean_date_param(from_date)
            where_clauses.append("DATE(r.paid_at) >= PARSE_DATE('%Y-%m-%d', @from_date)")
            params.append(bigquery.ScalarQueryParameter("from_date", "STRING", d))
        if to_date:
            d = _clean_date_param(to_date)
            where_clauses.append("DATE(r.paid_at) <= PARSE_DATE('%Y-%m-%d', @to_date)")
            params.append(bigquery.ScalarQueryParameter("to_date", "STRING", d))

        rep_query = f"""
        SELECT 
            r.repayment_id,
            r.customer_id,
            r.paid_at,
            r.amount,
            r.method,
            r.payer_name
        FROM `card_silver.card_repayments` r
        WHERE {" AND ".join(where_clauses)}
        ORDER BY r.paid_at ASC
        LIMIT 50
        """
        repayments = client.execute_query(rep_query, parameters=params)

        # Retrieve associated monthly summaries
        sum_query = """
        SELECT 
            customer_id,
            summary_month,
            month,
            total_spend,
            total_repaid,
            cash_repaid,
            repaid_by_others,
            total_repaid - total_spend AS repayment_excess
        FROM `card_gold.monthly_card_summary`
        WHERE customer_id = @customer_id
        ORDER BY month DESC
        LIMIT 6
        """
        summaries = client.execute_query(sum_query, parameters=params)

        return {
            "repayments": repayments,
            "monthly_summaries": summaries,
        }
    except Exception as e:
        logger.error(f"Error in get_repayments('{customer_id}'): {e}")
        return {"error": f"Failed retrieving repayments for '{customer_id}': {str(e)}", "retryable": is_retryable_error(e)}
