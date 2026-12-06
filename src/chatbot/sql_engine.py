"""
src/chatbot/sql_engine.py
Schema-driven BigQuery SQL generation, strict read-only safety validation,
and read-only query execution with PII masking and rate limiting.
"""

import logging
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import uuid4

from google.api_core.exceptions import GoogleAPIError
from google.cloud import bigquery
from google.genai import types as genai_types
from pydantic import BaseModel, Field

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.guardrails import PIIMasker
from src.chatbot.knowledge import SchemaKnowledgeRepository, TableSchema, get_schema_repository
from src.warehouse.bq_client import BigQueryWarehouseClient, IST, get_bq_client

logger = logging.getLogger("card_risk.chatbot.sql_engine")

FORBIDDEN_KEYWORDS = [
    "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE",
    "CREATE", "ALTER", "DROP", "REPLACE",
    "EXECUTE IMMEDIATE", "EXECUTE", "CALL", "PROCEDURE", "FUNCTION",
    "GRANT", "REVOKE", "ASSERT", "EXPORT DATA", "LOAD DATA",
]
FORBIDDEN_PATTERNS = [re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE) for kw in FORBIDDEN_KEYWORDS]
TABLE_EXTRACTION_PATTERN = re.compile(r"\b(?:FROM|JOIN)\s+`?([a-zA-Z0-9_\-\.]+)(?:`|\b)", re.IGNORECASE)
LIMIT_PATTERN = re.compile(r"\bLIMIT\s+(\d+)\b", re.IGNORECASE)

DYNAMIC_SQL_SYSTEM_PROMPT = """You are an expert BigQuery Standard SQL Generator for a Credit Card Fraud & Risk platform.
Generate ONE accurate, optimized, read-only BigQuery SQL query that satisfies the user's exact request.

STRICT RULES:
1. ONLY generate a single SELECT or WITH ... SELECT statement.
2. NEVER query INFORMATION_SCHEMA. Use only the exact table and column names from Schema Context.
3. Always use backticked fully-qualified table names (e.g. `card_silver.card_transactions`, `card_gold.alerts`).
4. Match BigQuery column types accurately:
   - `txn_timestamp`, `paid_at`, `event_time`, `load_timestamp` are DATETIME (use `DATETIME(...)`, `DATE(txn_timestamp)`, `DATETIME_DIFF(...)`).
   - `alert_date`, `dispute_date`, `note_date`, `summary_month`, `customer_since`, `onboarded_date` are DATE.
   - `run_time` is TIMESTAMP.
   - Exact enum values: `card_transactions.status` in ('APPROVED', 'DECLINED'); `channel` in ('IN_STORE', 'ONLINE', 'ATM'); `card_repayments.method` in ('CASH', 'TRANSFER'); `disputes.status` in ('OPEN', 'CONFIRMED_FRAUD', 'REJECTED'); `alerts.status` in ('NEW', 'OPEN', 'INVESTIGATING', 'REVIEWED_CLEAR', 'REVIEWED_ESCALATE').
5. If the user asks about "this alert", "this customer", or "this case", filter using the IDs in Active Context.
6. Include a LIMIT <= 500 and return ONLY the SQL query inside ```sql ... ``` fences.

Schema Context:
{schema_context}

Active Investigation Context:
{active_context}

Reference Context:
- Evaluation Month: '2026-09' | Baseline Window: '2026-07-01' to '2026-08-31' | Reference Date: DATE '2026-09-30'
- Currency: INR
"""


class SQLValidationResult(BaseModel):
    is_valid: bool
    sanitized_sql: str
    tables_accessed: List[str] = Field(default_factory=list)
    has_limit: bool = False
    injected_limit: Optional[int] = None
    violation_reasons: List[str] = Field(default_factory=list)
    is_readonly: bool = True


class QueryExecutionMetric(BaseModel):
    query_id: str
    user_question: str
    sql: str
    validation_status: str
    tables_accessed: List[str]
    execution_time_ms: float
    rows_returned: int
    bytes_processed: Optional[int] = None
    estimated_cost_usd: Optional[float] = None
    timestamp: str
    error: Optional[str] = None


class SQLSafetyValidator:
    """Ensures every generated query is a single, read-only SELECT/WITH statement with a safe LIMIT."""

    def __init__(self, max_allowed_limit: int = 500, default_limit: int = 100):
        self.max_allowed_limit = max_allowed_limit
        self.default_limit = default_limit

    @staticmethod
    def strip_comments(sql: str) -> str:
        no_multi = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        return re.sub(r"(--|#).*?$", "", no_multi, flags=re.MULTILINE).strip()

    @staticmethod
    def extract_tables(sql: str) -> List[str]:
        tables: Set[str] = set()
        for match in TABLE_EXTRACTION_PATTERN.findall(sql):
            clean = match.strip("`'\" ").lower()
            if clean and clean not in {"unnest", "lateral", "select", "where", "group", "having"}:
                tables.add(clean)
        return sorted(tables)

    def validate(self, sql: str, request_limit: int = 100) -> SQLValidationResult:
        violations: List[str] = []
        if not sql or not sql.strip():
            return SQLValidationResult(
                is_valid=False, sanitized_sql="", violation_reasons=["SQL query cannot be empty."], is_readonly=False
            )

        cleaned = self.strip_comments(sql)
        if ";" in cleaned:
            parts = [p.strip() for p in cleaned.split(";") if p.strip()]
            if len(parts) > 1:
                return SQLValidationResult(
                    is_valid=False,
                    sanitized_sql="",
                    violation_reasons=["Multiple statements separated by semicolon are forbidden."],
                    is_readonly=False,
                )
            cleaned = parts[0]

        first_match = re.match(r"^\s*([a-zA-Z]+)", cleaned)
        if not first_match or first_match.group(1).upper() not in ("SELECT", "WITH"):
            found = first_match.group(1).upper() if first_match else "UNKNOWN"
            violations.append(f"Statement must start with SELECT or WITH. Found '{found}'.")

        for pattern, kw in zip(FORBIDDEN_PATTERNS, FORBIDDEN_KEYWORDS):
            if kw == "REPLACE":
                if re.search(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?", cleaned, re.IGNORECASE) or re.search(
                    r"\bREPLACE\s+(?:TABLE|VIEW|PROCEDURE)\b", cleaned, re.IGNORECASE
                ):
                    violations.append("Forbidden DDL operation: CREATE OR REPLACE.")
                continue
            if pattern.search(cleaned):
                violations.append(f"Forbidden keyword '{kw}' detected in query.")

        if re.search(r"\bINFORMATION_SCHEMA\b", cleaned, re.IGNORECASE):
            violations.append("Direct INFORMATION_SCHEMA queries are blocked; use schema_context.yaml.")

        tables = self.extract_tables(cleaned)
        if violations:
            return SQLValidationResult(
                is_valid=False, sanitized_sql="", tables_accessed=tables, violation_reasons=violations, is_readonly=False
            )

        limit_match = LIMIT_PATTERN.search(cleaned)
        has_limit = False
        injected_limit = None
        effective_limit = min(request_limit or self.default_limit, self.max_allowed_limit)

        if limit_match:
            has_limit = True
            if int(limit_match.group(1)) > self.max_allowed_limit:
                cleaned = LIMIT_PATTERN.sub(f"LIMIT {self.max_allowed_limit}", cleaned)
                injected_limit = self.max_allowed_limit
        else:
            cleaned = f"{cleaned}\nLIMIT {effective_limit}"
            injected_limit = effective_limit

        return SQLValidationResult(
            is_valid=True,
            sanitized_sql=cleaned,
            tables_accessed=tables,
            has_limit=has_limit,
            injected_limit=injected_limit,
            is_readonly=True,
        )


class DynamicSQLGenerator:
    """Generates and repairs BigQuery SQL using SchemaKnowledgeRepository and SharedInvestigationContext."""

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

    @staticmethod
    def _extract_usage(resp: Any) -> Dict[str, int]:
        usage = getattr(resp, "usage_metadata", None)
        if not usage:
            return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        p = int(getattr(usage, "prompt_token_count", 0) or 0)
        c = int(getattr(usage, "candidates_token_count", 0) or 0)
        t = int(getattr(usage, "total_token_count", 0) or (p + c))
        return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": t}

    def generate(
        self,
        question: str,
        context: Optional[SharedInvestigationContext] = None,
        conversation_history: str = "",
        evidence_key: Optional[str] = None,
    ) -> Tuple[str, Dict[str, int]]:
        tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        ctx = context or SharedInvestigationContext()
        # Pass full schema context for user ad-hoc SQL queries so LLM never misses a table/join
        schema_query = f"{evidence_key} {question}" if evidence_key else None
        schema_prompt = self.schema_repo.get_schema_prompt_context(schema_query)

        if self.genai_client:
            system_inst = DYNAMIC_SQL_SYSTEM_PROMPT.format(
                schema_context=schema_prompt,
                active_context=ctx.to_prompt_summary(),
            )
            prompt = (
                f"Recent conversation:\n{conversation_history or '(none)'}\n\n"
                f"User / Investigation Requirement: {question}\n"
                "Generate the exact BigQuery Standard SQL query needed."
            )
            for attempt in range(3):
                try:
                    resp = self.genai_client.models.generate_content(
                        model=self.model_name,
                        contents=prompt,
                        config=genai_types.GenerateContentConfig(system_instruction=system_inst, temperature=0.0),
                    )
                    tokens = self._extract_usage(resp)
                    sql = self.normalize_sql_columns(self.extract_sql_block(resp.text or ""))
                    if sql:
                        return sql, tokens
                    break
                except Exception as e:
                    err_str = str(e)
                    if ("429" in err_str or "RESOURCE_EXHAUSTED" in err_str) and attempt < 2:
                        delay = 1.5 * (2 ** attempt)
                        logger.warning(f"LLM dynamic SQL rate-limited (429), retrying in {delay:.1f}s...")
                        time.sleep(delay)
                        continue
                    logger.warning(f"LLM dynamic SQL fallback (keeping client for retry): {e}")
                    break

        fallback_input = f"{evidence_key or ''} {question}".strip()
        return self.normalize_sql_columns(self._schema_driven_fallback(fallback_input, ctx)), tokens

    def generate_for_evidence(
        self,
        hypothesis_name: str,
        evidence_goal: str,
        context: SharedInvestigationContext,
        evidence_key: Optional[str] = None,
    ) -> Tuple[str, Dict[str, int]]:
        cust_id = context.customer.customer_id or "unknown"
        if self.genai_client:
            prompt = (
                f"Collect evidence for hypothesis '{hypothesis_name}': {evidence_goal}. "
                f"Target Customer ID: {cust_id}. Focus strictly on the requested evidence table(s)."
            )
            return self.generate(question=prompt, context=context, evidence_key=evidence_key)

        goal_with_key = f"{evidence_key or ''} {evidence_goal}".strip()
        return self.normalize_sql_columns(self._schema_driven_fallback(goal_with_key, context)), {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0
        }

    def repair_sql(
        self,
        failed_sql: str,
        error_message: str,
        question: str,
        context: Optional[SharedInvestigationContext] = None,
    ) -> Tuple[Optional[str], Dict[str, int]]:
        tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        healed = self.normalize_sql_columns(failed_sql)
        if healed.strip() != failed_sql.strip():
            return healed, tokens

        if self.genai_client:
            try:
                ctx = context or SharedInvestigationContext()
                system_inst = DYNAMIC_SQL_SYSTEM_PROMPT.format(
                    schema_context=self.schema_repo.get_schema_prompt_context(None),
                    active_context=ctx.to_prompt_summary(),
                )
                repair_prompt = (
                    f"SQL failed with error: {error_message}\n"
                    f"Failed SQL:\n```sql\n{failed_sql}\n```\n"
                    f"Original request: {question}\nReturn ONLY repaired SQL in ```sql ... ```."
                )
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=repair_prompt,
                    config=genai_types.GenerateContentConfig(system_instruction=system_inst, temperature=0.0),
                )
                tokens = self._extract_usage(resp)
                fixed = self.normalize_sql_columns(self.extract_sql_block(resp.text or ""))
                return (fixed or None), tokens
            except Exception as e:
                logger.warning(f"LLM SQL repair failed: {e}")
        return None, tokens

    def _schema_driven_fallback(self, question: str, ctx: SharedInvestigationContext) -> str:
        q = (question or "").lower()
        cust_id = ctx.customer.customer_id
        if not cust_id:
            m = re.search(r"\b(C\d{3,5}|C_\d{3,5}|CUST[-_]?\d+|\d{5})\b", question, re.IGNORECASE)
            if m:
                cust_id = m.group(1).upper()

        alert_id = ctx.alert.alert_id
        if not alert_id:
            am = re.search(r"\b(ALT[-_][A-Za-z0-9\-_]+)\b", question, re.IGNORECASE)
            if am:
                alert_id = am.group(1).upper()

        if ("top" in q or "highest" in q) and any(k in q for k in ("revenue", "spend", "purchase", "transaction")):
            lim = 10
            m_lim = re.search(r"top\s+(\d+)", q)
            if m_lim:
                lim = min(int(m_lim.group(1)), 500)
            return (
                "SELECT c.customer_id, c.full_name, c.home_city, m.total_spend AS total_revenue\n"
                "FROM `card_gold.monthly_card_summary` m\n"
                "JOIN `card_silver.customers` c ON m.customer_id = c.customer_id\n"
                "WHERE m.month = '2026-09'\nORDER BY m.total_spend DESC\n"
                f"LIMIT {lim}"
            )

        if any(w in q for w in ("monthly_summary", "monthly summary", "monthly spend", "baseline spend", "total_repaid", "repaid_by_others")):
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT customer_id, month, CAST(summary_month AS STRING) AS summary_month, "
                "total_spend, total_repaid, cash_repaid, repaid_by_others\n"
                f"FROM `card_gold.monthly_card_summary`\n{where}\nORDER BY summary_month DESC\nLIMIT 24"
            ).strip()

        if any(w in q for w in ("security event", "account event", "account_events", "takeover", "password", "phone change", "device")):
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT event_id, customer_id, event_type, CAST(event_time AS STRING) AS event_time\n"
                f"FROM `card_silver.account_events`\n{where}\nORDER BY event_time DESC\nLIMIT 50"
            ).strip()

        if any(w in q for w in ("repayment", "overpay", "payer", "mule", "aml", "cash deposit")):
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT repayment_id, customer_id, CAST(paid_at AS STRING) AS paid_at, amount, method, payer_name\n"
                f"FROM `card_silver.card_repayments`\n{where}\nORDER BY paid_at DESC\nLIMIT 50"
            ).strip()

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
                "FROM `card_gold.merchant_fraud_links`\nORDER BY cards_later_defrauded DESC\nLIMIT 25"
            )

        if "churn" in q:
            return (
                "SELECT COUNT(DISTINCT d.customer_id) AS customers_with_disputes, "
                "(SELECT COUNT(*) FROM `card_silver.customers`) AS total_customers, "
                "ROUND(COUNT(DISTINCT d.customer_id) * 100.0 / NULLIF((SELECT COUNT(*) FROM `card_silver.customers`), 0), 2) AS churn_dispute_rate_pct\n"
                "FROM `card_silver.disputes` d WHERE d.status = 'OPEN'"
            )

        if "dispute" in q or "chargeback" in q or "friendly fraud" in q:
            where = f"WHERE d.customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT d.dispute_id, d.customer_id, d.txn_id, CAST(d.dispute_date AS STRING) AS dispute_date, "
                "d.reason, d.status, t.merchant_id, t.amount, t.channel\n"
                f"FROM `card_silver.disputes` d LEFT JOIN `card_silver.card_transactions` t ON d.txn_id = t.txn_id\n"
                f"{where}\nORDER BY d.dispute_date DESC\nLIMIT 50"
            ).strip()

        if "note" in q or "travel" in q or "call log" in q:
            where = f"WHERE customer_id = '{cust_id}'" if cust_id else ""
            return (
                "SELECT note_id, customer_id, merchant_id, CAST(note_date AS STRING) AS note_date, note_type, note_text\n"
                f"FROM `card_silver.notes`\n{where}\nORDER BY note_date DESC\nLIMIT 25"
            ).strip()

        if cust_id and any(w in q for w in ("purchase", "purchases", "transaction", "transactions", "spend", "history", "velocity", "declined")):
            return (
                "SELECT t.txn_id, t.customer_id, c.full_name AS customer_name, t.merchant_id, m.merchant_name, m.category, "
                "t.amount, t.channel, t.txn_city, t.status, CAST(t.txn_timestamp AS STRING) AS txn_timestamp\n"
                "FROM `card_silver.card_transactions` t\n"
                "JOIN `card_silver.customers` c ON t.customer_id = c.customer_id\n"
                "LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id\n"
                f"WHERE t.customer_id = '{cust_id}'\nORDER BY t.txn_timestamp DESC\nLIMIT 50"
            )

        if any(w in q for w in ("policy", "policies", "alert", "alerts", "rule", "rules", "flag", "violation")):
            if alert_id:
                return f"SELECT * FROM `card_gold.alerts` WHERE alert_id = '{alert_id}' LIMIT 10"
            if cust_id:
                return f"SELECT * FROM `card_gold.alerts` WHERE customer_id = '{cust_id}' ORDER BY alert_date DESC LIMIT 50"
            return "SELECT alert_id, customer_id, rule_id, alert_date, observed_value, threshold_value, status FROM `card_gold.alerts` ORDER BY alert_date DESC LIMIT 50"

        if cust_id:
            return f"SELECT * FROM `card_silver.customers` WHERE customer_id = '{cust_id}' LIMIT 1"

        relevant = self.schema_repo.find_relevant_tables(question)
        if relevant:
            tbl: TableSchema = relevant[0]
            cols = ", ".join(c.name for c in tbl.columns[:8])
            return f"SELECT {cols}\nFROM `{tbl.full_table_name}`\nLIMIT 25"

        return "SELECT alert_id, customer_id, rule_id, alert_date, status FROM `card_gold.alerts` ORDER BY alert_date DESC LIMIT 10"


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 60, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.request_timestamps: List[float] = []

    def check_and_record(self) -> Tuple[bool, Optional[str]]:
        now = time.time()
        self.request_timestamps = [t for t in self.request_timestamps if now - t < self.window_seconds]
        if len(self.request_timestamps) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - self.request_timestamps[0])))
            return False, f"Rate limit reached ({self.max_requests} queries/minute). Wait {retry_after}s."
        self.request_timestamps.append(now)
        return True, None


class ReadOnlyQueryExecutor:
    """Executes validated read-only BigQuery SQL with rate limiting and automatic PII masking."""

    def __init__(
        self,
        base_client: Optional[BigQueryWarehouseClient] = None,
        max_rows_limit: int = 500,
        default_limit: int = 100,
        rate_limit_per_min: int = 60,
    ):
        self._base_client = base_client or get_bq_client()
        self.validator = SQLSafetyValidator(max_allowed_limit=max_rows_limit, default_limit=default_limit)
        self.rate_limiter = SlidingWindowRateLimiter(max_requests=rate_limit_per_min, window_seconds=60)
        self.recent_metrics: List[QueryExecutionMetric] = []

    @property
    def warehouse_client(self) -> BigQueryWarehouseClient:
        return self._base_client

    def execute_readonly_query(
        self,
        sql: str,
        user_question: str = "",
        request_limit: int = 100,
        timeout: int = 60,
        mask_pii: bool = True,
    ) -> Tuple[List[Dict[str, Any]], SQLValidationResult, QueryExecutionMetric]:
        query_id = f"Q-{uuid4().hex[:10]}"
        ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

        allowed, rate_msg = self.rate_limiter.check_and_record()
        if not allowed:
            self._record_metric(
                QueryExecutionMetric(
                    query_id=query_id,
                    user_question=PIIMasker.mask_text(user_question),
                    sql=PIIMasker.mask_text(sql),
                    validation_status="RATE_LIMITED",
                    tables_accessed=[],
                    execution_time_ms=0.0,
                    rows_returned=0,
                    timestamp=ts,
                    error=rate_msg,
                )
            )
            raise RuntimeError(rate_msg)

        validation = self.validator.validate(sql, request_limit=request_limit)
        if not validation.is_valid:
            err = "; ".join(validation.violation_reasons)
            self._record_metric(
                QueryExecutionMetric(
                    query_id=query_id,
                    user_question=PIIMasker.mask_text(user_question),
                    sql=PIIMasker.mask_text(sql),
                    validation_status="BLOCKED",
                    tables_accessed=validation.tables_accessed,
                    execution_time_ms=0.0,
                    rows_returned=0,
                    timestamp=ts,
                    error=f"SQL Validation Failed: {err}",
                )
            )
            raise PermissionError(f"Query rejected by SQL safety validator: {err}")

        sanitized_sql = validation.sanitized_sql
        start = time.perf_counter()
        bytes_processed = None
        rows: List[Dict[str, Any]] = []

        try:
            if self._base_client.client:
                job_config = bigquery.QueryJobConfig()
                job_config.use_legacy_sql = False
                job = self._base_client.client.query(sanitized_sql, job_config=job_config, timeout=timeout)
                results = job.result()
                bytes_processed = getattr(job, "total_bytes_processed", None)
                for row in results:
                    row_dict = {}
                    for k, v in row.items():
                        if hasattr(v, "isoformat"):
                            row_dict[k] = v.isoformat()
                        elif hasattr(v, "as_tuple"):
                            row_dict[k] = float(v)
                        elif isinstance(v, (bytes, bytearray)):
                            row_dict[k] = v.hex()
                        else:
                            row_dict[k] = v
                    rows.append(row_dict)
            else:
                rows = self._base_client.execute_query(sanitized_sql, timeout=timeout)

            if mask_pii:
                rows = PIIMasker.mask_rows(rows, tables_accessed=validation.tables_accessed)

            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            est_cost = round((bytes_processed / (1024 ** 4)) * 6.25, 6) if bytes_processed else None
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=PIIMasker.mask_text(user_question),
                sql=PIIMasker.mask_text(sanitized_sql),
                validation_status="EXECUTED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=elapsed_ms,
                rows_returned=len(rows),
                bytes_processed=bytes_processed,
                estimated_cost_usd=est_cost,
                timestamp=ts,
            )
            self._record_metric(metric)
            return rows, validation, metric

        except (GoogleAPIError, Exception) as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
            self._record_metric(
                QueryExecutionMetric(
                    query_id=query_id,
                    user_question=PIIMasker.mask_text(user_question),
                    sql=PIIMasker.mask_text(sanitized_sql),
                    validation_status="FAILED",
                    tables_accessed=validation.tables_accessed,
                    execution_time_ms=elapsed_ms,
                    rows_returned=0,
                    timestamp=ts,
                    error=str(exc),
                )
            )
            raise RuntimeError(str(exc)) from exc

    def _record_metric(self, metric: QueryExecutionMetric) -> None:
        self.recent_metrics.insert(0, metric)
        if len(self.recent_metrics) > 200:
            self.recent_metrics = self.recent_metrics[:200]
