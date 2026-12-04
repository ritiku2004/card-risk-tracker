"""
src/chatbot/query_generation/generator.py
Schema-driven dynamic BigQuery SQL generator.
Generates SQL from schema_context.yaml, SharedInvestigationContext, and FraudKnowledgeBase
without relying on hardcoded schemas or INFORMATION_SCHEMA queries.
"""

import logging
import re
from typing import Any, Dict, Optional, Set, Tuple

from google.genai import types as genai_types

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.knowledge import (
    SchemaKnowledgeRepository,
    TableSchema,
    get_schema_repository,
)

logger = logging.getLogger("card_risk.chatbot.query_generation.generator")

DYNAMIC_SQL_SYSTEM_PROMPT = """You are an expert BigQuery Fraud Investigation SQL Generator.
Generate syntactically valid, partition-aware, read-only BigQuery Standard SQL.

CRITICAL RULES:
1. ONLY generate a single SELECT or WITH ... SELECT statement.
2. NEVER query INFORMATION_SCHEMA. Use only the tables and relationships provided in Schema Context.
3. Always use backticked fully-qualified table names (e.g. `card_silver.customers`, `card_gold.alerts`).
4. Filter on partition keys (`txn_timestamp`, `alert_date`, `summary_month`, `event_time`, `dispute_date`, `paid_at`, `note_date`, `run_time`) when appropriate.
5. Always include a sensible LIMIT (<= 500).
6. Use exact physical column names from Schema Context (`txn_id`, `method`, `reason`, `event_time`, `card_silver.notes`).
7. Return ONLY raw SQL inside ```sql ... ``` fences.

Schema Context:
{schema_context}

Active Investigation Context:
{active_context}

Reference Context:
- Evaluation Period: '2026-09' (Reference Date: DATE '2026-09-30')
- Currency: INR
"""


class DynamicSQLGenerator:
    """
    Generates and repairs BigQuery SQL dynamically using SchemaKnowledgeRepository
    and SharedInvestigationContext.
    """

    def __init__(
        self,
        schema_repo: Optional[SchemaKnowledgeRepository] = None,
        genai_client: Any = None,
        model_name: str = "gemini-2.5-flash",
    ):
        self.schema_repo = schema_repo or get_schema_repository()
        self.genai_client = genai_client
        self.model_name = model_name

    @staticmethod
    def normalize_sql_columns(sql: str) -> str:
        if not sql:
            return sql
        sql = re.sub(r"\btransaction_id\b", "txn_id", sql, flags=re.IGNORECASE)
        sql = re.sub(r"\bpayment_method\b", "method", sql, flags=re.IGNORECASE)
        sql = re.sub(r"\bdispute_reason\b", "reason", sql, flags=re.IGNORECASE)
        sql = re.sub(r"\bevent_timestamp\b", "event_time", sql, flags=re.IGNORECASE)
        sql = re.sub(r"\b(?:card_silver\.)?support_notes\b", "card_silver.notes", sql, flags=re.IGNORECASE)
        return sql

    @staticmethod
    def extract_sql_block(text: str) -> str:
        cleaned = (text or "").strip()
        fence = re.search(r"```(?:sql)?\s*(.*?)\s*```", cleaned, re.DOTALL | re.IGNORECASE)
        return fence.group(1).strip() if fence else cleaned

    def generate(
        self,
        question: str,
        context: Optional[SharedInvestigationContext] = None,
        conversation_history: str = "",
        allowed_tables: Optional[Set[str]] = None,
    ) -> Tuple[str, Dict[str, int]]:
        """
        Generates a schema-driven SQL query and returns (sql, token_usage).
        """
        token_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        ctx = context or SharedInvestigationContext()
        schema_prompt = self.schema_repo.get_schema_prompt_context(
            query_text=f"{question} {ctx.to_prompt_summary()}",
            allowed_tables=allowed_tables,
        )

        if self.genai_client:
            try:
                system_inst = DYNAMIC_SQL_SYSTEM_PROMPT.format(
                    schema_context=schema_prompt,
                    active_context=ctx.to_prompt_summary(),
                )
                prompt = (
                    f"Recent conversation:\n{conversation_history or '(none)'}\n\n"
                    f"Latest analyst/investigation request: {question}\n\n"
                    "Generate optimal read-only BigQuery SQL."
                )
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_inst,
                        temperature=0.0,
                    ),
                )
                usage = getattr(resp, "usage_metadata", None)
                if usage:
                    token_usage["prompt_tokens"] = getattr(usage, "prompt_token_count", 0) or 0
                    token_usage["completion_tokens"] = getattr(usage, "candidates_token_count", 0) or 0
                    token_usage["total_tokens"] = getattr(usage, "total_token_count", 0) or (
                        token_usage["prompt_tokens"] + token_usage["completion_tokens"]
                    )
                sql = self.normalize_sql_columns(self.extract_sql_block(resp.text or ""))
                if sql:
                    return sql, token_usage
            except Exception as e:
                err_str = str(e)
                logger.warning(f"LLM dynamic SQL generation fallback: {err_str}")
                if "404" in err_str or "403" in err_str or "NOT_FOUND" in err_str:
                    self.genai_client = None

        return self.normalize_sql_columns(self._schema_driven_fallback(question, ctx, allowed_tables)), token_usage

    def generate_for_evidence(
        self,
        hypothesis_name: str,
        evidence_goal: str,
        context: SharedInvestigationContext,
        allowed_tables: Optional[Set[str]] = None,
    ) -> Tuple[str, Dict[str, int]]:
        """Generates SQL tailored to prove or disprove a specific investigation hypothesis."""
        cust_id = context.customer.customer_id
        alert_id = context.alert.alert_id
        question = (
            f"Collect evidence for hypothesis '{hypothesis_name}': {evidence_goal}. "
            f"Customer ID: {cust_id or 'unknown'}, Alert ID: {alert_id or 'unknown'}."
        )
        return self.generate(question=question, context=context, allowed_tables=allowed_tables)

    def repair_sql(
        self,
        failed_sql: str,
        error_message: str,
        question: str,
        context: Optional[SharedInvestigationContext] = None,
        allowed_tables: Optional[Set[str]] = None,
    ) -> Optional[str]:
        healed = self.normalize_sql_columns(failed_sql)
        if healed.strip() != failed_sql.strip():
            return healed

        if self.genai_client:
            try:
                ctx = context or SharedInvestigationContext()
                schema_prompt = self.schema_repo.get_schema_prompt_context(
                    query_text=question,
                    allowed_tables=allowed_tables,
                )
                system_inst = DYNAMIC_SQL_SYSTEM_PROMPT.format(
                    schema_context=schema_prompt,
                    active_context=ctx.to_prompt_summary(),
                )
                repair_prompt = (
                    f"The SQL failed with error: {error_message}\n"
                    f"Failed SQL:\n```sql\n{failed_sql}\n```\n"
                    f"Original request: {question}\n"
                    "Return ONLY the repaired SQL in a ```sql code block."
                )
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=repair_prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_inst,
                        temperature=0.0,
                    ),
                )
                fixed = self.normalize_sql_columns(self.extract_sql_block(resp.text or ""))
                return fixed or None
            except Exception as e:
                logger.warning(f"LLM SQL repair failed: {e}")
        return None

    def _schema_driven_fallback(
        self,
        question: str,
        ctx: SharedInvestigationContext,
        allowed_tables: Optional[Set[str]] = None,
    ) -> str:
        """
        Deterministic schema-driven SQL builder using SchemaKnowledgeRepository metadata
        when LLM is unavailable or running offline.
        """
        q = (question or "").lower()

        cust_id = ctx.customer.customer_id
        if not cust_id:
            m = re.search(r"\b(C\d{3,5}|C_\d{3,5}|CUST[-_]?\d+|\d{5})\b", question, re.IGNORECASE)
            if m:
                cust_id = m.group(1).upper()
            else:
                cust_phrase = re.search(
                    r"(?:customer|cust(?:omer)?_id|cardholder)\s*[:#=]?\s*([A-Za-z0-9_\-]+)",
                    question,
                    re.IGNORECASE,
                )
                if cust_phrase:
                    cand = cust_phrase.group(1).strip()
                    if cand.lower() not in (
                        "s", "by", "in", "for", "with", "who", "from", "and",
                        "or", "to", "at", "details", "revenue", "spend", "purchases",
                    ):
                        cust_id = cand

        alert_id = ctx.alert.alert_id
        if not alert_id:
            am = re.search(r"\b(ALT[-_][A-Za-z0-9\-_]+)\b", question, re.IGNORECASE)
            if am:
                alert_id = am.group(1).upper()

        # Top customers by revenue/spend
        if ("top" in q or "highest" in q) and any(k in q for k in ("revenue", "spend", "purchase", "transaction")):
            limit_num = 10
            m_lim = re.search(r"top\s+(\d+)", q)
            if m_lim:
                limit_num = min(int(m_lim.group(1)), 500)
            return (
                "SELECT\n"
                "    c.customer_id,\n"
                "    c.full_name,\n"
                "    c.home_city,\n"
                "    m.total_spend AS total_revenue\n"
                "FROM `card_gold.monthly_card_summary` m\n"
                "JOIN `card_silver.customers` c ON m.customer_id = c.customer_id\n"
                "WHERE m.month = '2026-09'\n"
                "ORDER BY m.total_spend DESC\n"
                f"LIMIT {limit_num}"
            )

        # Security / account events / device history
        if any(w in q for w in ("security event", "account event", "account_events", "takeover", "password", "phone change", "device")):
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT event_id, customer_id, event_type, CAST(event_time AS STRING) AS event_time\n"
                "FROM `card_silver.account_events`\n"
                f"{where}\n"
                "ORDER BY event_time DESC\n"
                "LIMIT 50"
            ).strip()

        # Repayments / AML / mule
        if any(w in q for w in ("repayment", "overpay", "payer", "mule", "aml", "cash deposit")):
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT repayment_id, customer_id, CAST(paid_at AS STRING) AS paid_at, amount, method, payer_name\n"
                "FROM `card_silver.card_repayments`\n"
                f"{where}\n"
                "ORDER BY paid_at DESC\n"
                "LIMIT 50"
            ).strip()

        # Merchant / CPP / compromise
        if any(w in q for w in ("merchant", "compromise", "cpp", "collusion", "skimming")):
            if cust_id:
                return (
                    "SELECT m.merchant_id, m.merchant_name, m.category, m.merchant_type, m.city, "
                    "COALESCE(mfl.cards_later_defrauded, 0) AS cards_later_defrauded\n"
                    "FROM `card_silver.merchants` m\n"
                    "LEFT JOIN `card_gold.merchant_fraud_links` mfl ON m.merchant_id = mfl.merchant_id\n"
                    f"WHERE m.merchant_id IN (SELECT DISTINCT merchant_id FROM `card_silver.card_transactions` WHERE customer_id = '{cust_id}')\n"
                    "LIMIT 25"
                )
            return (
                "SELECT merchant_id, merchant_name, category, city, cards_used, cards_later_defrauded\n"
                "FROM `card_gold.merchant_fraud_links`\n"
                "ORDER BY cards_later_defrauded DESC\n"
                "LIMIT 25"
            )

        # Churn or disputes
        if "churn" in q:
            return (
                "SELECT\n"
                "    COUNT(DISTINCT d.customer_id) AS customers_with_disputes,\n"
                "    (SELECT COUNT(*) FROM `card_silver.customers`) AS total_customers,\n"
                "    ROUND(COUNT(DISTINCT d.customer_id) * 100.0 / NULLIF((SELECT COUNT(*) FROM `card_silver.customers`), 0), 2) AS churn_dispute_rate_pct\n"
                "FROM `card_silver.disputes` d\n"
                "WHERE d.status = 'OPEN'"
            )

        if "dispute" in q or "chargeback" in q or "friendly fraud" in q:
            where = f"WHERE d.customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT d.dispute_id, d.customer_id, d.txn_id, CAST(d.dispute_date AS STRING) AS dispute_date, "
                "d.reason, d.status, t.merchant_id, t.amount, t.channel\n"
                "FROM `card_silver.disputes` d\n"
                "LEFT JOIN `card_silver.card_transactions` t ON d.txn_id = t.txn_id\n"
                f"{where}\n"
                "ORDER BY d.dispute_date DESC\n"
                "LIMIT 50"
            ).strip()

        # Notes / call logs / travel notice
        if "note" in q or "travel" in q or "call log" in q:
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT note_id, customer_id, merchant_id, CAST(note_date AS STRING) AS note_date, note_type, note_text\n"
                "FROM `card_silver.notes`\n"
                f"{where}\n"
                "ORDER BY note_date DESC\n"
                "LIMIT 25"
            ).strip()

        # Alerts / policies / rules
        if any(w in q for w in ("policy", "policies", "alert", "alerts", "rule", "rules", "flag", "violation")):
            if alert_id:
                return (
                    "SELECT alert_id, customer_id, rule_id, alert_date, observed_value, threshold_value, triggering_ids, status\n"
                    "FROM `card_gold.alerts`\n"
                    f"WHERE alert_id = '{alert_id}'\n"
                    "LIMIT 10"
                )
            if cust_id:
                return (
                    "SELECT alert_id, customer_id, rule_id, alert_date, observed_value, threshold_value, triggering_ids, status\n"
                    "FROM `card_gold.alerts`\n"
                    f"WHERE customer_id = '{cust_id}'\n"
                    "ORDER BY alert_date DESC\n"
                    "LIMIT 50"
                )
            return (
                "SELECT alert_id, customer_id, rule_id, alert_date, observed_value, threshold_value, status\n"
                "FROM `card_gold.alerts`\n"
                "ORDER BY alert_date DESC\n"
                "LIMIT 50"
            )

        # Transactions for customer or last N days
        if cust_id and any(w in q for w in ("purchase", "purchases", "transaction", "transactions", "spend", "order", "history", "velocity", "declined")):
            return (
                "SELECT\n"
                "    t.txn_id,\n"
                "    t.customer_id,\n"
                "    c.full_name AS customer_name,\n"
                "    t.merchant_id,\n"
                "    m.merchant_name,\n"
                "    t.amount,\n"
                "    t.channel,\n"
                "    t.txn_city,\n"
                "    t.status,\n"
                "    t.txn_timestamp\n"
                "FROM `card_silver.card_transactions` t\n"
                "JOIN `card_silver.customers` c ON t.customer_id = c.customer_id\n"
                "LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id\n"
                f"WHERE t.customer_id = '{cust_id}'\n"
                "ORDER BY t.txn_timestamp DESC\n"
                "LIMIT 100"
            )

        if "purchase" in q or "transaction" in q:
            days = 30
            m_days = re.search(r"(\d+)\s+days", q)
            if m_days:
                days = int(m_days.group(1))
            return (
                "SELECT\n"
                "    t.txn_id,\n"
                "    t.customer_id,\n"
                "    c.full_name AS customer_name,\n"
                "    t.merchant_id,\n"
                "    m.merchant_name,\n"
                "    t.amount,\n"
                "    t.channel,\n"
                "    t.txn_timestamp\n"
                "FROM `card_silver.card_transactions` t\n"
                "JOIN `card_silver.customers` c ON t.customer_id = c.customer_id\n"
                "LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id\n"
                f"WHERE DATE(t.txn_timestamp) >= DATE_SUB(DATE '2026-09-30', INTERVAL {days} DAY)\n"
                "ORDER BY t.txn_timestamp DESC\n"
                "LIMIT 100"
            )

        # Customer profile lookup
        if cust_id:
            return (
                "SELECT *\n"
                "FROM `card_silver.customers`\n"
                f"WHERE customer_id = '{cust_id}'\n"
                "LIMIT 1"
            )

        # Schema-driven generic table selection based on relevant table match
        relevant = self.schema_repo.find_relevant_tables(question)
        if allowed_tables is not None:
            relevant = [t for t in relevant if t.full_table_name in allowed_tables]
        if relevant:
            tbl: TableSchema = relevant[0]
            cols = ", ".join(c.name for c in tbl.columns[:8])
            return f"SELECT {cols}\nFROM `{tbl.full_table_name}`\nLIMIT 25"

        return (
            "SELECT alert_id, customer_id, rule_id, alert_date, status\n"
            "FROM `card_gold.alerts`\n"
            "ORDER BY alert_date DESC\n"
            "LIMIT 10"
        )
