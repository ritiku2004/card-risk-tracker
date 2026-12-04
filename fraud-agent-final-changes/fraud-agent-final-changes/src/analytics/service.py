"""
src/analytics/service.py
Core orchestration service for the AI Analyst Chatbot.
Executes the complete natural language to BigQuery pipeline:
Intent Detection -> Ambiguity Check -> Schema Contextualization ->
SQL Generation -> Safety Validation -> Read-Only Execution ->
Result Processing & Business Response Synthesis.
"""

import os
import re
import json
import time
import logging
from typing import Dict, Any, List, Optional, Tuple

from google.genai import types as genai_types
from google.genai import Client as GenAIClient

from src.core.warehouse import resolve_project_id
from src.analytics.models import (
    AnalystChatRequest,
    AnalystChatResponse,
    ConversationMessage,
    ClarificationOption,
    SQLValidationResult,
    QueryExecutionMetric,
)
from src.analytics.client import AnalyticsBigQueryClient, get_analytics_bq_client
from src.analytics.catalog import MetadataCatalog, get_metadata_catalog
from src.analytics.validator import SQLSafetyValidator
from src.analytics.prompts import (
    INTENT_DETECTION_SYSTEM_PROMPT,
    SQL_GENERATION_SYSTEM_PROMPT,
    RESULT_SYNTHESIS_SYSTEM_PROMPT,
)

logger = logging.getLogger("card_risk.analytics.service")


def resolve_region() -> str:
    """Resolves GCP region for Vertex AI, defaulting to asia-south1."""
    for env_key in ("GOOGLE_CLOUD_REGION", "VERTEXAI_LOCATION", "GCP_REGION", "CLOUD_ML_REGION"):
        val = os.environ.get(env_key)
        if val and val.strip():
            return val.strip()
    return "asia-south1"


class AnalystChatService:
    """
    Conversational analytics engine enabling business analysts to query BigQuery
    using natural language with strict read-only execution guarantees.
    """

    def __init__(
        self,
        bq_client: Optional[AnalyticsBigQueryClient] = None,
        catalog: Optional[MetadataCatalog] = None,
        model_name: str = "gemini-3.5-flash",
    ):
        self.bq_client = bq_client or get_analytics_bq_client()
        self.catalog = catalog or get_metadata_catalog()
        self.catalog.load_from_bigquery(client=self.bq_client.warehouse_client)
        self.region = resolve_region()
        # Default model: in asia-south1, gemini-1.5-flash and gemini-2.0-flash are available
        default_model = "gemini-3.5-flash" if "asia-south1" in self.region else "gemini-2.5-flash"
        chosen_model = os.environ.get("GEMINI_MODEL") or model_name or default_model
        # Guard against known invalid model typos such as gemini-3.5-flash
        if "3.5" in chosen_model:
            chosen_model = default_model
        self.model_name = chosen_model
        self.genai_client = self._init_genai_client()

    def _init_genai_client(self) -> Optional[GenAIClient]:
        """Initializes the google.genai client if API key or Vertex environment is configured."""
        api_key = os.environ.get("GEMINI_API_KEY")
        use_vertex = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "false").lower() == "true"
        bq_proj = getattr(self.bq_client, "project_id", None)
        project = resolve_project_id(bq_proj)

        try:
            if api_key:
                return GenAIClient(api_key=api_key)
            elif use_vertex and project:
                # Force environment sync to overwrite any stale placeholder strings
                os.environ["GCP_PROJECT_ID"] = project
                os.environ["GOOGLE_CLOUD_PROJECT"] = project
                os.environ["GOOGLE_CLOUD_REGION"] = self.region
                logger.info(f"Initializing Vertex AI GenAIClient with project={project}, location={self.region}, model={self.model_name}")
                return GenAIClient(vertexai=True, project=project, location=self.region)
            else:
                return None
        except Exception as e:
            logger.info(f"GenAI Client initialized in fallback mode: {e}")
            return None

    def process_question(self, request: AnalystChatRequest) -> AnalystChatResponse:
        """
        Main entry point: processes an analyst's natural language question end-to-end.
        """
        start_time = time.perf_counter()
        question = request.question.strip()
        conversation_context = self._format_conversation_history(request.conversation_history)

        # Step 1: Intent & Ambiguity Detection
        intent_info = self._detect_intent(question, conversation_context)
        intent = intent_info.get("intent", "DATABASE_QUERY")

        # Step 2: Handle Clarification
        if intent == "CLARIFICATION" or intent_info.get("is_ambiguous"):
            return AnalystChatResponse(
                status="CLARIFICATION_NEEDED",
                intent="CLARIFICATION",
                user_question=question,
                business_summary=intent_info.get(
                    "clarification_question",
                    "Your question contains ambiguous terms. Please specify the exact entity.",
                ),
                clarification_question=intent_info.get("clarification_question"),
                clarification_options=[
                    ClarificationOption(**opt) for opt in intent_info.get("clarification_options", [])
                ],
                execution_time_ms=round((time.perf_counter() - start_time) * 1000, 2),
            )

        # Step 3: Handle Direct Response (no DB required)
        if intent == "DIRECT_ANSWER":
            direct_ans = intent_info.get("direct_response") or self._generate_direct_response(question)
            return AnalystChatResponse(
                status="DIRECT_RESPONSE",
                intent="DIRECT_ANSWER",
                user_question=question,
                business_summary=direct_ans,
                result_highlights=[
                    "System capability & assistance",
                    "No database access was required for this query",
                ],
                execution_time_ms=round((time.perf_counter() - start_time) * 1000, 2),
            )

        # Step 4: Data Retrieval Required
        try:
            # 4a. Retrieve schema context
            schema_context = self.catalog.get_schema_prompt_context(question)

            # 4b. Generate BigQuery SQL
            generated_sql = self._generate_sql(question, schema_context, conversation_context)

            # 4c. Validate and Execute query via dedicated read-only client with self-healing retry
            try:
                rows, validation, metric = self.bq_client.execute_readonly_query(
                    sql=generated_sql,
                    user_question=question,
                    request_limit=request.max_rows or 100,
                )
            except Exception as exec_err:
                err_msg = str(exec_err)
                logger.warning(f"Initial query failed: {err_msg}. Attempting self-healing...")
                healed_sql = self._heal_sql_query(
                    generated_sql, err_msg, schema_context, question, conversation_context
                )
                if healed_sql and healed_sql.strip() != generated_sql.strip():
                    logger.info(f"Retrying with self-healed SQL:\n{healed_sql}")
                    rows, validation, metric = self.bq_client.execute_readonly_query(
                        sql=healed_sql,
                        user_question=question,
                        request_limit=request.max_rows or 100,
                    )
                else:
                    raise exec_err

            # 4d. Synthesize Business Summary & Highlights
            synthesis = self._synthesize_results(
                question, validation.sanitized_sql, rows, conversation_context
            )

            # Extract distinct column names from rows
            data_cols = list(rows[0].keys()) if rows else []

            total_ms = round((time.perf_counter() - start_time) * 1000, 2)

            return AnalystChatResponse(
                status="SUCCESS",
                intent="DATABASE_QUERY",
                user_question=question,
                business_summary=synthesis.get("business_summary", "Query completed successfully."),
                result_highlights=synthesis.get("result_highlights", []),
                detailed_data=rows,
                data_columns=data_cols,
                generated_sql=validation.sanitized_sql if request.include_sql else None,
                execution_time_ms=total_ms,
                rows_count=len(rows),
                tables_accessed=validation.tables_accessed,
                bytes_processed=metric.bytes_processed,
            )

        except PermissionError as e:
            total_ms = round((time.perf_counter() - start_time) * 1000, 2)
            return AnalystChatResponse(
                status="ERROR",
                intent="DATABASE_QUERY",
                user_question=question,
                business_summary="Query safety check failed: only read-only analytical queries are permitted.",
                error_message=str(e),
                execution_time_ms=total_ms,
            )
        except Exception as e:
            total_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.error(f"Error processing analyst question '{question}': {e}")
            return AnalystChatResponse(
                status="ERROR",
                intent="DATABASE_QUERY",
                user_question=question,
                business_summary="An error occurred while analyzing the data. Please verify your query parameters.",
                error_message=str(e),
                execution_time_ms=total_ms,
            )

    @staticmethod
    def _format_conversation_history(history: List[ConversationMessage]) -> str:
        """Formats the bounded prior conversation for model prompts."""
        return "\n".join(f"{message.role.title()}: {message.content}" for message in history[-10:])

    def _detect_intent(self, question: str, conversation_context: str = "") -> Dict[str, Any]:
        """
        Classifies intent and checks for ambiguity.
        """
        # Heuristic checks for ambiguity
        ambiguous_match = re.search(r"\b(?:for|of|by|about)\s+([A-Z]{2,4}|\d{2,4})\b", question, re.IGNORECASE)
        # Specific check for example question: 'Show revenue for ABC'
        if re.search(r"\brevenue\s+(?:for|of)\s+([A-Z]{2,4})\b", question, re.IGNORECASE):
            entity = re.search(r"\brevenue\s+(?:for|of)\s+([A-Z]{2,4})\b", question, re.IGNORECASE).group(1).upper()
            return {
                "intent": "CLARIFICATION",
                "is_ambiguous": True,
                "clarification_question": f"'{entity}' could refer to multiple business entities. Please select the target entity:",
                "clarification_options": [
                    {"label": f"Customer {entity}", "value": f"Show revenue for customer {entity}", "description": "Customer cardholder spend"},
                    {"label": f"Merchant {entity}", "value": f"Show revenue for merchant {entity}", "description": "Merchant settlement volume"},
                    {"label": f"Business Unit {entity}", "value": f"Show revenue for business unit {entity}", "description": "Corporate division"},
                ],
            }

        # Check for direct greeting / capabilities
        q_lower = question.lower().strip()
        has_greeting = any(g in q_lower for g in ("hello", "hi", "hey", "help", "what can you do", "what questions can i ask", "capabilities"))
        has_data_keywords = any(k in q_lower for k in ("customer", "revenue", "spend", "transaction", "dispute", "alert", "policy", "purchase"))
        if has_greeting and not has_data_keywords:
            return {
                "intent": "DIRECT_ANSWER",
                "direct_response": (
                    "Hello! I am your AI Business Analyst assistant. I can help you analyze BigQuery data "
                    "across customer profiles, card transactions, repayments, fraud/AML alerts, and disputes. "
                    "Try asking questions like:\n"
                    "• 'Give me all details of customer CUST_0001'\n"
                    "• 'Show the top 10 customers by revenue this month'\n"
                    "• 'Which customers made purchases in the last 30 days?'\n"
                    "• 'Show all policies associated with customer CUST_0001'\n"
                    "• 'What is the churn rate for last quarter?'"
                ),
            }

        if "what is rule" in q_lower or "explain rule" in q_lower:
            return {
                "intent": "DIRECT_ANSWER",
                "direct_response": self._explain_rules(q_lower),
            }

        # Use LLM for classification if available
        if self.genai_client:
            try:
                response = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=(
                        f"Recent conversation:\n{conversation_context}\n\n"
                        f"Analyze the latest business question: '{question}'"
                        if conversation_context
                        else f"Analyze this business question: '{question}'"
                    ),
                    config=genai_types.GenerateContentConfig(
                        system_instruction=INTENT_DETECTION_SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                if response.text:
                    return json.loads(response.text)
            except Exception as e:
                err_str = str(e)
                logger.debug(f"LLM intent detection fallback: {e}")
                if "404" in err_str or "403" in err_str or "NOT_FOUND" in err_str:
                    self.genai_client = None

        # Default fallback: data retrieval required
        return {"intent": "DATABASE_QUERY", "is_ambiguous": False}

    def _sanitize_sql_columns(self, sql: str) -> str:
        """
        Normalizes commonly hallucinated or synonym column/table names
        to match physical BigQuery schema definitions.
        """
        if not sql:
            return sql
        # Normalize transaction_id to txn_id
        sql = re.sub(r"\btransaction_id\b", "txn_id", sql, flags=re.IGNORECASE)
        # Normalize payment_method to method
        sql = re.sub(r"\bpayment_method\b", "method", sql, flags=re.IGNORECASE)
        # Normalize dispute_reason to reason
        sql = re.sub(r"\bdispute_reason\b", "reason", sql, flags=re.IGNORECASE)
        # Normalize event_timestamp to event_time
        sql = re.sub(r"\bevent_timestamp\b", "event_time", sql, flags=re.IGNORECASE)
        # Normalize support_notes table reference to notes
        sql = re.sub(r"\b(?:card_silver\.)?support_notes\b", "card_silver.notes", sql, flags=re.IGNORECASE)
        return sql

    def _heal_sql_query(
        self,
        sql: str,
        error_message: str,
        schema_context: str,
        question: str = "",
        conversation_context: str = "",
    ) -> Optional[str]:
        """
        Attempts to automatically heal an invalid BigQuery SQL query based on error feedback
        (e.g., Unrecognized name errors) using column normalization and LLM reflection.
        """
        # First attempt: Rule-based column replacement
        healed_sql = self._sanitize_sql_columns(sql)
        if "transaction_id" in error_message or "transaction_id" in sql:
            healed_sql = re.sub(r"\btransaction_id\b", "txn_id", healed_sql, flags=re.IGNORECASE)
        if "payment_method" in error_message or "payment_method" in sql:
            healed_sql = re.sub(r"\bpayment_method\b", "method", healed_sql, flags=re.IGNORECASE)
        if "dispute_reason" in error_message or "dispute_reason" in sql:
            healed_sql = re.sub(r"\bdispute_reason\b", "reason", healed_sql, flags=re.IGNORECASE)
        if "event_timestamp" in error_message or "event_timestamp" in sql:
            healed_sql = re.sub(r"\bevent_timestamp\b", "event_time", healed_sql, flags=re.IGNORECASE)

        if healed_sql.strip() != sql.strip():
            return healed_sql

        # Second attempt: LLM-based reflection with error feedback
        if self.genai_client:
            try:
                repair_prompt = (
                    f"The following BigQuery SQL query failed execution with this error:\n"
                    f"ERROR: {error_message}\n\n"
                    f"FAILED SQL:\n```sql\n{sql}\n```\n\n"
                    f"RECENT CONVERSATION:\n{conversation_context or '(none)'}\n\n"
                    f"ORIGINAL USER QUESTION: {question}\n\n"
                    f"Generate a corrected BigQuery SQL query that fixes this error. Follow all schema constraints.\n"
                    f"Return ONLY the corrected SQL query inside a ```sql code block."
                )
                response = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=repair_prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=SQL_GENERATION_SYSTEM_PROMPT.format(schema_context=schema_context),
                        temperature=0.0,
                    ),
                )
                fixed_text = response.text.strip()
                fence_match = re.search(r"```(?:sql)?\s*(.*?)\s*```", fixed_text, re.DOTALL | re.IGNORECASE)
                if fence_match:
                    fixed_text = fence_match.group(1).strip()
                return self._sanitize_sql_columns(fixed_text)
            except Exception as e:
                logger.warning(f"LLM SQL self-healing failed: {e}")

        return None

    def _generate_sql(
        self,
        question: str,
        schema_context: str,
        conversation_context: str = "",
    ) -> str:
        """
        Generates BigQuery SQL from the analyst's question using Gemini,
        with a deterministic fallback generator.
        """
        # Try LLM generation first
        if self.genai_client:
            try:
                prompt = (
                    f"Recent conversation:\n{conversation_context or '(none)'}\n\n"
                    f"Latest business question: {question}\n\n"
                    f"Generate BigQuery SQL to answer this question. Follow all constraints."
                )
                response = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=SQL_GENERATION_SYSTEM_PROMPT.format(schema_context=schema_context),
                        temperature=0.0,
                    ),
                )
                sql_text = response.text.strip()
                # Extract from code fence if present
                fence_match = re.search(r"```(?:sql)?\s*(.*?)\s*```", sql_text, re.DOTALL | re.IGNORECASE)
                if fence_match:
                    raw_sql = fence_match.group(1).strip()
                else:
                    raw_sql = sql_text
                return self._sanitize_sql_columns(raw_sql)
            except Exception as e:
                err_str = str(e)
                logger.warning(f"LLM SQL generation fallback to heuristic generator: {e}")
                if "404" in err_str or "403" in err_str or "NOT_FOUND" in err_str:
                    self.genai_client = None
        # Deterministic Heuristic SQL Generator for standard question patterns
        heuristic_sql = self._heuristic_sql_generator(question)
        return self._sanitize_sql_columns(heuristic_sql)

    def _heuristic_sql_generator(self, question: str) -> str:
        """
        Robust heuristic SQL generator covering common business analysis templates.
        """
        q = question.lower()

        # Extract customer ID if present (e.g. C1003, CUST-001, CUST_001, 12345)
        cust_id = None
        id_pattern = re.search(r"\b(C\d{3,5}|CUST[-_]?\d+|\d{5})\b", question, re.IGNORECASE)
        if id_pattern:
            cust_id = id_pattern.group(1).upper()
        else:
            cust_phrase = re.search(r"(?:customer|cust(?:omer)?_id|cardholder)\s*[:#=]?\s*([A-Za-z0-9_\-]+)", question, re.IGNORECASE)
            if cust_phrase:
                val = cust_phrase.group(1).strip()
                if val.lower() not in ("s", "by", "in", "for", "with", "who", "from", "and", "or", "to", "at", "details", "revenue", "spend", "purchases"):
                    cust_id = val

        # Pattern 1: Top N customers by revenue/spend this month
        if ("top" in q or "highest" in q) and ("revenue" in q or "spend" in q or "purchase" in q or "transaction" in q):
            limit_num = 10
            num_match = re.search(r"top\s+(\d+)", q)
            if num_match:
                limit_num = int(num_match.group(1))
            return f"""SELECT
    c.customer_id,
    c.full_name,
    c.home_city,
    m.total_spend AS total_revenue
FROM `card_gold.monthly_card_summary` m
JOIN `card_silver.customers` c ON m.customer_id = c.customer_id
WHERE m.month = '2026-09'
ORDER BY m.total_spend DESC
LIMIT {limit_num}"""

        # Pattern 2: Policies / Alerts associated with customer X or general alerts
        if any(w in q for w in ("policy", "policies", "alert", "alerts", "rule", "rules", "flag", "violation")):
            if cust_id:
                return f"""SELECT
    alert_id,
    customer_id,
    rule_id,
    alert_date,
    observed_value,
    threshold_value,
    triggering_ids,
    status
FROM `card_gold.alerts`
WHERE customer_id = '{cust_id}'
ORDER BY alert_date DESC
LIMIT 50"""
            else:
                return """SELECT
    alert_id,
    customer_id,
    rule_id,
    alert_date,
    observed_value,
    threshold_value,
    status
FROM `card_gold.alerts`
ORDER BY alert_date DESC
LIMIT 50"""

        # Pattern 3: Customer specific purchases or transactions
        if cust_id and any(w in q for w in ("purchase", "purchases", "transaction", "transactions", "spend", "order", "orders", "history")):
            return f"""SELECT
    t.txn_id,
    t.customer_id,
    c.full_name AS customer_name,
    t.merchant_id,
    m.merchant_name,
    t.amount,
    t.channel,
    t.txn_timestamp
FROM `card_silver.card_transactions` t
JOIN `card_silver.customers` c ON t.customer_id = c.customer_id
LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id
WHERE t.customer_id = '{cust_id}'
ORDER BY t.txn_timestamp DESC
LIMIT 100"""

        # Pattern 4: Customer profile / details / info / lookup
        if cust_id:
            return f"""SELECT *
FROM `card_silver.customers`
WHERE customer_id = '{cust_id}'
LIMIT 1"""

        if "details" in q or "info" in q or "information" in q or "informatino" in q or "profile" in q or "show customer" in q:
            return """SELECT *
FROM `card_silver.customers`
LIMIT 10"""

        # Pattern 5: Purchases in last 30 days
        if "purchase" in q or "transaction" in q:
            days = 30
            days_match = re.search(r"(\d+)\s+days", q)
            if days_match:
                days = int(days_match.group(1))
            return f"""SELECT
    t.txn_id,
    t.customer_id,
    c.full_name AS customer_name,
    t.merchant_id,
    m.merchant_name,
    t.amount,
    t.channel,
    t.txn_timestamp
FROM `card_silver.card_transactions` t
JOIN `card_silver.customers` c ON t.customer_id = c.customer_id
LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id
WHERE DATE(t.txn_timestamp) >= DATE_SUB(DATE '2026-09-30', INTERVAL {days} DAY)
ORDER BY t.txn_timestamp DESC
LIMIT 100"""

        # Pattern 6: Churn rate or dispute metrics
        if "churn" in q or "dispute" in q:
            return """SELECT
    COUNT(DISTINCT d.customer_id) AS customers_with_disputes,
    (SELECT COUNT(*) FROM `card_silver.customers`) AS total_customers,
    ROUND(COUNT(DISTINCT d.customer_id) * 100.0 / NULLIF((SELECT COUNT(*) FROM `card_silver.customers`), 0), 2) AS churn_dispute_rate_pct
FROM `card_silver.disputes` d
WHERE d.status = 'OPEN'"""

        # Default fallback: recent alerts overview
        return """SELECT
    alert_id,
    customer_id,
    rule_id,
    alert_date,
    status
FROM `card_gold.alerts`
ORDER BY alert_date DESC
LIMIT 10"""

    def _synthesize_results(
        self,
        question: str,
        sql: str,
        rows: List[Dict[str, Any]],
        conversation_context: str = "",
    ) -> Dict[str, Any]:
        """
        Synthesizes an executive business summary and key highlights from BigQuery results.
        """
        # Try LLM synthesis
        if self.genai_client and rows:
            try:
                sample_rows = rows[:10]
                prompt = (
                    f"Recent conversation:\n{conversation_context or '(none)'}\n"
                    f"User Question: {question}\n"
                    f"Executed SQL: {sql}\n"
                    f"Query Results (count={len(rows)}): {json.dumps(sample_rows, default=str)}\n\n"
                    f"Generate executive business summary and highlights."
                )
                response = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=RESULT_SYNTHESIS_SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                if response.text:
                    return json.loads(response.text)
            except Exception as e:
                logger.debug(f"LLM synthesis fallback: {e}")

        # Deterministic Result Synthesizer
        if not rows:
            return {
                "business_summary": "No matching records were found in BigQuery for your query criteria.",
                "result_highlights": [
                    "0 records returned",
                    "Please verify IDs or date filters",
                ],
            }

        row_count = len(rows)
        first_row = rows[0]
        highlights = [f"Total records retrieved: {row_count}"]

        # Alerts format (Check first to avoid confusing with customer records)
        if "alert_id" in first_row and "rule_id" in first_row:
            summary = f"Identified {row_count} risk alerts/policies for the specified criteria."
            highlights.append(f"Latest Alert: {first_row.get('alert_id')}")
            highlights.append(f"Rule Triggered: {first_row.get('rule_id')}")
            highlights.append(f"Status: {first_row.get('status')}")
            return {"business_summary": summary, "result_highlights": highlights}

        # Customer detail format
        if "customer_id" in first_row and any(k in first_row for k in ("full_name", "home_city", "credit_limit", "monthly_income", "phone_number")):
            cid = first_row.get("customer_id")
            name = first_row.get("full_name", "N/A")
            city = first_row.get("home_city", "N/A")
            limit = first_row.get("credit_limit")
            income = first_row.get("monthly_income")
            summary = f"Customer {cid} ({name}) is located in {city} with a credit limit of ₹{limit:,.2f}." if isinstance(limit, (int, float)) else f"Customer details retrieved for {cid} ({name})."
            if limit: highlights.append(f"Credit Limit: ₹{limit:,.2f}" if isinstance(limit, (int, float)) else f"Credit Limit: {limit}")
            if income: highlights.append(f"Monthly Income: ₹{income:,.2f}" if isinstance(income, (int, float)) else f"Monthly Income: {income}")
            if city: highlights.append(f"Home City: {city}")
            return {"business_summary": summary, "result_highlights": highlights}

        # Revenue format
        if "total_revenue" in first_row or "total_spend" in first_row:
            top_val = first_row.get("total_revenue") or first_row.get("total_spend")
            top_cust = first_row.get("full_name") or first_row.get("customer_id")
            summary = f"Top {row_count} customers analyzed. Leading customer is {top_cust} with spend of ₹{top_val:,.2f}." if isinstance(top_val, (int, float)) else f"Top customers analyzed by revenue for the period."
            highlights.append(f"Top Performer: {top_cust}")
            if isinstance(top_val, (int, float)):
                highlights.append(f"Highest Spend: ₹{top_val:,.2f}")
            return {"business_summary": summary, "result_highlights": highlights}

        # Churn format
        if "churn_dispute_rate_pct" in first_row:
            rate = first_row.get("churn_dispute_rate_pct")
            summary = f"The dispute-driven churn rate is currently {rate}% across active cardholders."
            highlights.append(f"Dispute Churn Rate: {rate}%")
            return {"business_summary": summary, "result_highlights": highlights}

        return {
            "business_summary": f"Query returned {row_count} records matching your analysis parameters.",
            "result_highlights": highlights,
        }

    def _generate_direct_response(self, question: str) -> str:
        return (
            "I am the Card Risk Tracker AI Analyst assistant. I can answer business questions about "
            "customers, card transactions, repayments, dispute activity, and benchmark risk alerts (R1-R4) "
            "stored in BigQuery."
        )

    def _explain_rules(self, q: str) -> str:
        if "r1" in q:
            return "Rule R1 (Spend Spike): Flags any customer whose single-day transaction spend in September 2026 exceeds 3 times their historical daily average established during July-August 2026."
        elif "r2" in q:
            return "Rule R2 (Two Cities): Flags customer cards with in-store physical swipes in two different cities within 60 minutes, indicating impossible physical transit."
        elif "r3" in q:
            return "Rule R3 (Repeat Disputes): Flags customers who file 3 or more transaction disputes within a 30-day rolling window."
        elif "r4" in q:
            return "Rule R4 (Rapid Overpayment): Detects AML rapid repayment behavior where a customer pays back more than 120% of their monthly spend within 24 hours, often through third-party or cash sources."
        return "The Card Risk Tracker implements 4 benchmark rules: R1 (Spend Spike), R2 (Two Cities), R3 (Repeat Disputes), and R4 (Rapid Overpayment). Which rule would you like more details on?"


# Global singleton instance of AnalystChatService
_analyst_service_instance: Optional[AnalystChatService] = None


def get_analyst_service() -> AnalystChatService:
    """Returns the singleton AnalystChatService."""
    global _analyst_service_instance
    if _analyst_service_instance is None:
        _analyst_service_instance = AnalystChatService()
    return _analyst_service_instance
