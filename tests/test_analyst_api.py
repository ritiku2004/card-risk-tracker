"""
tests/test_analyst_api.py
Direct endpoint integration tests for FastAPI AI Analyst Chatbot routes.
Tests request validation, serialization, query execution, and catalog endpoints.
"""

import pytest
import json
from src.ui.app import (
    analyst_chat,
    get_analyst_catalog,
    get_analyst_history,
    validate_analyst_sql,
    ValidateSqlRequest,
)
from src.analytics.models import AnalystChatRequest, AnalystChatResponse
from src.analytics.client import AnalyticsBigQueryClient
from tests.test_analytics_client import MockWarehouseClient
import src.analytics.client as client_module
import src.analytics.service as service_module


@pytest.fixture(autouse=True)
def setup_mock_analytics_client():
    mock_wh = MockWarehouseClient()
    mock_client = AnalyticsBigQueryClient(base_client=mock_wh)
    service = service_module.AnalystChatService(bq_client=mock_client)
    # Patch singletons
    client_module._analytics_bq_client = mock_client
    service_module._analyst_service_instance = service
    yield
    client_module._analytics_bq_client = None
    service_module._analyst_service_instance = None


def test_api_chat_customer_details():
    req = AnalystChatRequest(question="Give me all details of customer 12345")
    resp = analyst_chat(req)

    assert isinstance(resp, AnalystChatResponse)
    assert resp.status == "SUCCESS"
    assert resp.intent == "DATABASE_QUERY"
    assert "12345" in resp.business_summary or "John Doe" in resp.business_summary
    assert len(resp.detailed_data) > 0
    assert resp.detailed_data[0]["customer_id"] == "12345"
    assert resp.generated_sql is not None


def test_api_chat_clarification():
    req = AnalystChatRequest(question="Show revenue for ABC")
    resp = analyst_chat(req)

    assert resp.status == "CLARIFICATION_NEEDED"
    assert len(resp.clarification_options) >= 2


def test_api_chat_direct_response():
    req = AnalystChatRequest(question="Hello, how can you help me?")
    resp = analyst_chat(req)

    assert resp.status == "DIRECT_RESPONSE"
    assert len(resp.detailed_data) == 0
    assert "AI Business Analyst" in resp.business_summary or "Card Risk" in resp.business_summary


def test_api_catalog():
    response = get_analyst_catalog()
    assert response.status_code == 200
    body = json.loads(response.body)
    assert "tables" in body
    table_names = [t["full_table_name"] for t in body["tables"]]
    assert "card_silver.customers" in table_names
    assert "card_gold.monthly_card_summary" in table_names
    assert "card_gold.alerts" in table_names


def test_api_history():
    # Trigger a query first
    analyst_chat(AnalystChatRequest(question="Give me all details of customer 12345"))

    response = get_analyst_history(limit=10)
    assert response.status_code == 200
    body = json.loads(response.body)
    assert "history" in body
    assert len(body["history"]) > 0
    assert body["history"][0]["validation_status"] == "EXECUTED"


def test_api_validate_sql_valid():
    req = ValidateSqlRequest(sql="SELECT customer_id FROM card_silver.customers")
    response = validate_analyst_sql(req)

    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["is_valid"] is True
    assert body["is_readonly"] is True
    assert "LIMIT" in body["sanitized_sql"]


def test_api_validate_sql_forbidden():
    req = ValidateSqlRequest(sql="DROP TABLE card_silver.customers")
    response = validate_analyst_sql(req)

    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["is_valid"] is False
    assert len(body["violation_reasons"]) > 0
