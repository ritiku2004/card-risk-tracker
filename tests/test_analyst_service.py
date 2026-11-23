"""
tests/test_analyst_service.py
Unit tests for AnalystChatService: intent detection, clarification handling,
SQL generation, read-only execution, and business result synthesis.
"""

import pytest
from unittest.mock import MagicMock
from pydantic import ValidationError
from src.analytics.models import AnalystChatRequest, ConversationMessage
from src.analytics.service import AnalystChatService
from src.analytics.client import AnalyticsBigQueryClient
from src.analytics.catalog import MetadataCatalog
from tests.test_analytics_client import MockWarehouseClient


@pytest.fixture
def service():
    mock_wh = MockWarehouseClient()
    bq_client = AnalyticsBigQueryClient(base_client=mock_wh)
    catalog = MetadataCatalog()
    return AnalystChatService(bq_client=bq_client, catalog=catalog)


def test_direct_answer_greeting(service):
    req = AnalystChatRequest(question="Hello, what questions can I ask?")
    resp = service.process_question(req)

    assert resp.status == "DIRECT_RESPONSE"
    assert resp.intent == "DIRECT_ANSWER"
    assert "AI Business Analyst" in resp.business_summary or "Card Risk" in resp.business_summary
    assert len(resp.detailed_data) == 0


def test_direct_answer_rule_explanation(service):
    req = AnalystChatRequest(question="What is rule R1?")
    resp = service.process_question(req)

    assert resp.status == "DIRECT_RESPONSE"
    assert "Spend Spike" in resp.business_summary


def test_clarification_handling_for_ambiguous_question(service):
    req = AnalystChatRequest(question="Show revenue for ABC")
    resp = service.process_question(req)

    assert resp.status == "CLARIFICATION_NEEDED"
    assert resp.intent == "CLARIFICATION"
    assert len(resp.clarification_options) >= 2
    option_labels = [opt.label for opt in resp.clarification_options]
    assert any("Customer ABC" in label for label in option_labels)
    assert any("Merchant ABC" in label for label in option_labels)


def test_customer_details_query(service):
    req = AnalystChatRequest(question="Give me all details of customer 12345")
    resp = service.process_question(req)

    assert resp.status == "SUCCESS"
    assert resp.intent == "DATABASE_QUERY"
    assert len(resp.detailed_data) == 1
    assert resp.detailed_data[0]["customer_id"] == "12345"
    assert "card_silver.customers" in resp.generated_sql
    assert "12345" in resp.business_summary or "John Doe" in resp.business_summary
    assert len(resp.result_highlights) > 0


def test_top_customers_revenue_query(service):
    req = AnalystChatRequest(question="Show the top 10 customers by revenue this month")
    resp = service.process_question(req)

    assert resp.status == "SUCCESS"
    assert resp.intent == "DATABASE_QUERY"
    assert "card_gold.monthly_card_summary" in resp.generated_sql
    assert "LIMIT 10" in resp.generated_sql
    assert resp.execution_time_ms >= 0


def test_purchases_last_30_days_query(service):
    req = AnalystChatRequest(question="Which customers made purchases in the last 30 days?")
    resp = service.process_question(req)

    assert resp.status == "SUCCESS"
    assert "card_silver.card_transactions" in resp.generated_sql
    assert "30 DAY" in resp.generated_sql or "txn_timestamp" in resp.generated_sql


def test_customer_transaction_query_uses_physical_txn_id_column(service):
    req = AnalystChatRequest(question="Get me all transactions for customer C1003")
    resp = service.process_question(req)

    assert resp.status == "SUCCESS"
    assert "t.txn_id" in resp.generated_sql
    assert "t.transaction_id" not in resp.generated_sql


def test_request_limits_conversation_history_to_ten_messages():
    history = [
        ConversationMessage(role="user", content=f"Question {index}")
        for index in range(11)
    ]

    with pytest.raises(ValidationError):
        AnalystChatRequest(question="Follow-up", conversation_history=history)


def test_sql_generation_receives_recent_conversation(service):
    service.genai_client = MagicMock()
    service.genai_client.models.generate_content.return_value.text = (
        "```sql\nSELECT customer_id FROM `card_silver.customers` LIMIT 1\n```"
    )
    history = "User: Show me customer C1003\nAssistant: Customer details retrieved."

    sql = service._generate_sql("What about transactions?", "schema context", history)

    prompt = service.genai_client.models.generate_content.call_args.kwargs["contents"]
    assert history in prompt
    assert "What about transactions?" in prompt
    assert "card_silver.customers" in sql


def test_policies_associated_with_customer_query(service):
    req = AnalystChatRequest(question="Show all policies associated with customer ABC123")
    resp = service.process_question(req)

    assert resp.status == "SUCCESS"
    assert "card_gold.alerts" in resp.generated_sql
    assert "ABC123" in resp.generated_sql


def test_churn_rate_query(service):
    req = AnalystChatRequest(question="What is the churn rate for last quarter?")
    resp = service.process_question(req)

    assert resp.status == "SUCCESS"
    assert "card_silver.disputes" in resp.generated_sql or "churn" in resp.generated_sql.lower()
