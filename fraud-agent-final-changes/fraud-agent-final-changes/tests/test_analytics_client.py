"""
tests/test_analytics_client.py
Unit tests for AnalyticsBigQueryClient: isolation, execution safeguards,
read-only enforcement, rate limiting, and PII masking.
"""

import pytest
from unittest.mock import MagicMock
from src.analytics.client import AnalyticsBigQueryClient, sanitize_pii
from src.core.warehouse import BigQueryWarehouseClient


class MockWarehouseClient(BigQueryWarehouseClient):
    """Mock warehouse client returning deterministic rows without network access."""

    def __init__(self):
        self.project_id = "test-project"
        self.client = None
        self.executed_queries = []

    def execute_query(self, query: str, parameters=None, timeout=60):
        self.executed_queries.append(query)
        # Return mock customer record
        if "customers" in query.lower():
            return [
                {
                    "customer_id": "12345",
                    "full_name": "John Doe",
                    "home_city": "DEL",
                    "credit_limit": 250000.0,
                    "customer_since": "2024-01-15",
                }
            ]
        elif "monthly_card_summary" in query.lower():
            return [
                {
                    "customer_id": "CUST_001",
                    "full_name": "Alice Smith",
                    "total_revenue": 450000.0,
                }
            ]
        return [{"count": 1}]


@pytest.fixture
def mock_client():
    mock_wh = MockWarehouseClient()
    return AnalyticsBigQueryClient(base_client=mock_wh, max_rows_limit=200, default_limit=50)


def test_execute_readonly_query_success(mock_client):
    sql = "SELECT customer_id, full_name FROM card_silver.customers WHERE customer_id = '12345'"
    rows, val, metric = mock_client.execute_readonly_query(sql, user_question="Details of customer 12345")

    assert len(rows) == 1
    assert rows[0]["customer_id"] == "12345"
    assert val.is_valid is True
    assert val.is_readonly is True
    assert metric.validation_status == "EXECUTED"
    assert metric.rows_returned == 1
    assert metric.execution_time_ms >= 0


def test_execute_readonly_query_rejects_ddl(mock_client):
    sql = "DROP TABLE card_silver.customers"
    with pytest.raises(PermissionError) as exc_info:
        mock_client.execute_readonly_query(sql)

    assert "rejected" in str(exc_info.value).lower()
    # Check that query was logged as BLOCKED
    history = mock_client.get_audit_history()
    assert len(history) > 0
    assert history[0].validation_status == "BLOCKED"


def test_execute_readonly_query_rejects_dml(mock_client):
    sql = "DELETE FROM card_silver.card_transactions WHERE amount < 100"
    with pytest.raises(PermissionError):
        mock_client.execute_readonly_query(sql)

    history = mock_client.get_audit_history()
    assert history[0].validation_status == "BLOCKED"


def test_rate_limiter_blocks_flooding():
    # Setup client with rate limit of 3 queries per minute
    mock_wh = MockWarehouseClient()
    limited_client = AnalyticsBigQueryClient(base_client=mock_wh, rate_limit_per_min=3)

    sql = "SELECT * FROM card_silver.customers"
    # Execute 3 times successfully
    for _ in range(3):
        rows, _, _ = limited_client.execute_readonly_query(sql)
        assert len(rows) == 1

    # 4th execution should be blocked by rate limiter
    with pytest.raises(RuntimeError) as exc_info:
        limited_client.execute_readonly_query(sql)

    assert "rate limit reached" in str(exc_info.value).lower()


def test_pii_sanitization():
    raw_text = "Check account for card 4111-2222-3333-4444 and email customer@example.com"
    sanitized = sanitize_pii(raw_text)

    assert "4111-2222-3333-4444" not in sanitized
    assert "[MASKED_CARD]" in sanitized
    assert "customer@example.com" not in sanitized
    assert "[MASKED_EMAIL]" in sanitized
