"""
src/analytics/client.py
Dedicated Read-Only BigQuery Client Wrapper for the AI Analyst Chatbot.
Fulfills architectural isolation and read-only enforcement constraints without requiring
additional GCP IAM or infrastructure changes by wrapping the existing client with strict
application-layer security validation, rate limiting, and execution safeguards.
"""

import os
import time
import re
from uuid import uuid4
import logging
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime, timezone, timedelta

from google.cloud import bigquery
from google.api_core.exceptions import GoogleAPIError

from src.warehouse.bq_client import get_bq_client, BigQueryWarehouseClient, IST
from src.analytics.validator import SQLSafetyValidator
from src.analytics.models import SQLValidationResult, QueryExecutionMetric

logger = logging.getLogger("card_risk.analytics.client")

# PII Masking regex for safe logging
PII_CARD_PATTERN = re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b")
PII_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b")


def sanitize_pii(text: str) -> str:
    """Masks credit card numbers and email addresses in logged strings."""
    if not text:
        return text
    sanitized = PII_CARD_PATTERN.sub("[MASKED_CARD]", text)
    sanitized = PII_EMAIL_PATTERN.sub("[MASKED_EMAIL]", sanitized)
    return sanitized


class SimpleRateLimiter:
    """
    Sliding window in-memory rate limiter to prevent query flooding or runaway queries.
    """

    def __init__(self, max_requests: int = 30, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.request_timestamps: List[float] = []

    def check_and_record(self) -> Tuple[bool, Optional[str]]:
        now = time.time()
        # Drop timestamps older than the window
        self.request_timestamps = [t for t in self.request_timestamps if now - t < self.window_seconds]
        if len(self.request_timestamps) >= self.max_requests:
            retry_after = int(self.window_seconds - (now - self.request_timestamps[0]))
            return False, f"Rate limit reached ({self.max_requests} queries/minute). Please wait {retry_after}s."
        self.request_timestamps.append(now)
        return True, None


class AnalyticsBigQueryClient:
    """
    Dedicated read-only BigQuery wrapper for AI Analyst queries.
    Enforces application-layer SQL safety, rejects DDL/DML, caps result sizes,
    and captures performance metrics.
    """

    def __init__(
        self,
        base_client: Optional[BigQueryWarehouseClient] = None,
        max_rows_limit: int = 500,
        default_limit: int = 100,
        rate_limit_per_min: int = 30,
    ):
        self._base_client = base_client or get_bq_client()
        self.validator = SQLSafetyValidator(max_allowed_limit=max_rows_limit, default_limit=default_limit)
        self.rate_limiter = SimpleRateLimiter(max_requests=rate_limit_per_min, window_seconds=60)
        self.max_rows_limit = max_rows_limit
        self.default_limit = default_limit
        self.recent_metrics: List[QueryExecutionMetric] = []
        self._max_audit_logs = 100

    @property
    def warehouse_client(self) -> BigQueryWarehouseClient:
        """Underlying warehouse client, also used for live schema discovery."""
        return self._base_client

    def execute_readonly_query(
        self,
        sql: str,
        user_question: str = "",
        request_limit: int = 100,
        timeout: int = 60,
    ) -> Tuple[List[Dict[str, Any]], SQLValidationResult, QueryExecutionMetric]:
        """
        Executes a validated read-only SQL query against BigQuery.

        Args:
            sql: The generated SQL string.
            user_question: Natural language question that triggered the query (for logging).
            request_limit: Desired row limit.
            timeout: Query timeout in seconds.

        Returns:
            Tuple containing:
                - List of result rows as JSON-serializable dictionaries
                - SQLValidationResult object
                - QueryExecutionMetric with timing, rows, and audit stats

        Raises:
            PermissionError: If the SQL contains forbidden DDL/DML or multiple statements.
            RuntimeError: If rate limit exceeded or BigQuery execution fails.
        """
        query_id = f"Q-{uuid4().hex[:10]}"
        timestamp_now = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

        # 1. Rate Limiting Check
        allowed, rate_msg = self.rate_limiter.check_and_record()
        if not allowed:
            logger.warning(f"Rate limit exceeded for query {query_id}: {rate_msg}")
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=sanitize_pii(user_question),
                sql=sanitize_pii(sql),
                validation_status="RATE_LIMITED",
                tables_accessed=[],
                execution_time_ms=0.0,
                rows_returned=0,
                timestamp=timestamp_now,
                error=rate_msg,
            )
            self._record_metric(metric)
            raise RuntimeError(rate_msg)

        # 2. Strict SQL Safety Validation
        validation = self.validator.validate(sql, request_limit=request_limit)
        if not validation.is_valid:
            error_reason = "; ".join(validation.violation_reasons)
            logger.error(
                f"[SECURITY ALERT] Blocked non-read-only or unsafe query [{query_id}]: {error_reason}\n"
                f"SQL: {sanitize_pii(sql)}"
            )
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=sanitize_pii(user_question),
                sql=sanitize_pii(sql),
                validation_status="BLOCKED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=0.0,
                rows_returned=0,
                timestamp=timestamp_now,
                error=f"SQL Validation Failed: {error_reason}",
            )
            self._record_metric(metric)
            raise PermissionError(f"Query rejected by SQL safety validator: {error_reason}")

        # 3. Execution using underlying BigQuery Client with timer and metrics
        sanitized_query = validation.sanitized_sql
        start_time = time.perf_counter()
        bytes_processed = None
        rows: List[Dict[str, Any]] = []

        try:
            # Execute with job configuration to inspect job metadata if possible
            if self._base_client.client:
                job_config = bigquery.QueryJobConfig()
                job_config.use_legacy_sql = False
                query_job = self._base_client.client.query(
                    sanitized_query,
                    job_config=job_config,
                    timeout=timeout,
                )
                bq_results = query_job.result()
                bytes_processed = getattr(query_job, "total_bytes_processed", None)

                for row in bq_results:
                    row_dict = {}
                    for key, val in row.items():
                        if hasattr(val, "isoformat"):
                            row_dict[key] = val.isoformat()
                        elif hasattr(val, "as_tuple"):
                            row_dict[key] = float(val)
                        elif isinstance(val, (bytes, bytearray)):
                            row_dict[key] = val.hex()
                        else:
                            row_dict[key] = val
                    rows.append(row_dict)
            else:
                # Fallback to base client's execute_query
                rows = self._base_client.execute_query(sanitized_query, timeout=timeout)

            execution_time_ms = round((time.perf_counter() - start_time) * 1000, 2)

            # Estimate cost ($6.25 per TB on BigQuery on-demand pricing)
            estimated_cost = None
            if bytes_processed:
                tb_processed = bytes_processed / (1024 ** 4)
                estimated_cost = round(tb_processed * 6.25, 6)

            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=sanitize_pii(user_question),
                sql=sanitize_pii(sanitized_query),
                validation_status="EXECUTED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=execution_time_ms,
                rows_returned=len(rows),
                bytes_processed=bytes_processed,
                estimated_cost_usd=estimated_cost,
                timestamp=timestamp_now,
            )
            self._record_metric(metric)
            logger.info(
                f"Analytics query [{query_id}] executed successfully in {execution_time_ms}ms "
                f"({len(rows)} rows returned, tables: {validation.tables_accessed})"
            )
            return rows, validation, metric

        except GoogleAPIError as e:
            execution_time_ms = round((time.perf_counter() - start_time) * 1000, 2)
            err_msg = f"BigQuery API Error: {str(e)}"
            logger.error(f"Error executing analytics query [{query_id}]: {err_msg}")
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=sanitize_pii(user_question),
                sql=sanitize_pii(sanitized_query),
                validation_status="FAILED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=execution_time_ms,
                rows_returned=0,
                timestamp=timestamp_now,
                error=err_msg,
            )
            self._record_metric(metric)
            raise RuntimeError(err_msg) from e
        except Exception as e:
            execution_time_ms = round((time.perf_counter() - start_time) * 1000, 2)
            err_msg = f"Unexpected query execution error: {str(e)}"
            logger.error(f"Unexpected error [{query_id}]: {err_msg}")
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=sanitize_pii(user_question),
                sql=sanitize_pii(sanitized_query),
                validation_status="FAILED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=execution_time_ms,
                rows_returned=0,
                timestamp=timestamp_now,
                error=err_msg,
            )
            self._record_metric(metric)
            raise RuntimeError(err_msg) from e

    def _record_metric(self, metric: QueryExecutionMetric):
        """Appends to the in-memory circular audit buffer."""
        self.recent_metrics.insert(0, metric)
        if len(self.recent_metrics) > self._max_audit_logs:
            self.recent_metrics.pop()

    def get_audit_history(self, limit: int = 50) -> List[QueryExecutionMetric]:
        """Returns the recent query audit records."""
        return self.recent_metrics[:limit]


# Global singleton instance of AnalyticsBigQueryClient
_analytics_bq_client: Optional[AnalyticsBigQueryClient] = None


def get_analytics_bq_client() -> AnalyticsBigQueryClient:
    """Returns the singleton instance of the dedicated AnalyticsBigQueryClient."""
    global _analytics_bq_client
    if _analytics_bq_client is None:
        _analytics_bq_client = AnalyticsBigQueryClient()
    return _analytics_bq_client
