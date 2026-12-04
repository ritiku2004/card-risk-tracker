"""
src/chatbot/analytics/executor.py
Dedicated Read-Only Query Executor with RBAC enforcement, SQL safety validation,
rate limiting, PII masking, and execution telemetry.
"""

import logging
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from google.api_core.exceptions import GoogleAPIError
from google.cloud import bigquery
from pydantic import BaseModel

from src.chatbot.guardrails import GuardrailsManager, UserPrincipal
from src.chatbot.query_generation import SQLSafetyValidator, SQLValidationResult
from src.warehouse.bq_client import BigQueryWarehouseClient, IST, get_bq_client

logger = logging.getLogger("card_risk.chatbot.analytics.executor")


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


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int = 30, window_seconds: int = 60):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.request_timestamps: List[float] = []

    def check_and_record(self) -> Tuple[bool, Optional[str]]:
        now = time.time()
        self.request_timestamps = [t for t in self.request_timestamps if now - t < self.window_seconds]
        if len(self.request_timestamps) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - self.request_timestamps[0])))
            return False, f"Rate limit reached ({self.max_requests} queries/minute). Please wait {retry_after}s."
        self.request_timestamps.append(now)
        return True, None


class ReadOnlyQueryExecutor:
    """Executes validated read-only SQL against BigQuery with RBAC and PII masking."""

    def __init__(
        self,
        base_client: Optional[BigQueryWarehouseClient] = None,
        guardrails: Optional[GuardrailsManager] = None,
        max_rows_limit: int = 500,
        default_limit: int = 100,
        rate_limit_per_min: int = 60,
    ):
        self._base_client = base_client or get_bq_client()
        self.guardrails = guardrails or GuardrailsManager()
        self.validator = SQLSafetyValidator(max_allowed_limit=max_rows_limit, default_limit=default_limit)
        self.rate_limiter = SlidingWindowRateLimiter(max_requests=rate_limit_per_min, window_seconds=60)
        self.max_rows_limit = max_rows_limit
        self.default_limit = default_limit
        self.recent_metrics: List[QueryExecutionMetric] = []
        self._max_audit_logs = 200

    @property
    def warehouse_client(self) -> BigQueryWarehouseClient:
        return self._base_client

    def execute_readonly_query(
        self,
        sql: str,
        user_question: str = "",
        request_limit: int = 100,
        timeout: int = 60,
        principal: Optional[UserPrincipal] = None,
        mask_pii: bool = True,
    ) -> Tuple[List[Dict[str, Any]], SQLValidationResult, QueryExecutionMetric]:
        query_id = f"Q-{uuid4().hex[:10]}"
        timestamp_now = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

        allowed, rate_msg = self.rate_limiter.check_and_record()
        if not allowed:
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=self.guardrails.mask_text(user_question),
                sql=self.guardrails.mask_text(sql),
                validation_status="RATE_LIMITED",
                tables_accessed=[],
                execution_time_ms=0.0,
                rows_returned=0,
                timestamp=timestamp_now,
                error=rate_msg,
            )
            self._record_metric(metric)
            raise RuntimeError(rate_msg)

        validation = self.validator.validate(sql, request_limit=request_limit)
        if not validation.is_valid:
            error_reason = "; ".join(validation.violation_reasons)
            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=self.guardrails.mask_text(user_question),
                sql=self.guardrails.mask_text(sql),
                validation_status="BLOCKED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=0.0,
                rows_returned=0,
                timestamp=timestamp_now,
                error=f"SQL Validation Failed: {error_reason}",
            )
            self._record_metric(metric)
            raise PermissionError(f"Query rejected by SQL safety validator: {error_reason}")

        # RBAC check on tables accessed
        if principal is not None:
            authz = self.guardrails.authorize_tables(principal, validation.tables_accessed)
            if not authz.allowed:
                metric = QueryExecutionMetric(
                    query_id=query_id,
                    user_question=self.guardrails.mask_text(user_question),
                    sql=self.guardrails.mask_text(validation.sanitized_sql),
                    validation_status="FORBIDDEN_RBAC",
                    tables_accessed=validation.tables_accessed,
                    execution_time_ms=0.0,
                    rows_returned=0,
                    timestamp=timestamp_now,
                    error=authz.reason,
                )
                self._record_metric(metric)
                raise PermissionError(authz.reason or "Access denied by RBAC policy.")

        sanitized_query = validation.sanitized_sql
        start_time = time.perf_counter()
        bytes_processed = None
        rows: List[Dict[str, Any]] = []

        try:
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
                rows = self._base_client.execute_query(sanitized_query, timeout=timeout)

            if mask_pii:
                rows = self.guardrails.mask_rows(rows, tables_accessed=validation.tables_accessed)

            execution_time_ms = round((time.perf_counter() - start_time) * 1000, 2)
            estimated_cost = None
            if bytes_processed:
                estimated_cost = round((bytes_processed / (1024 ** 4)) * 6.25, 6)

            metric = QueryExecutionMetric(
                query_id=query_id,
                user_question=self.guardrails.mask_text(user_question),
                sql=self.guardrails.mask_text(sanitized_query),
                validation_status="EXECUTED",
                tables_accessed=validation.tables_accessed,
                execution_time_ms=execution_time_ms,
                rows_returned=len(rows),
                bytes_processed=bytes_processed,
                estimated_cost_usd=estimated_cost,
                timestamp=timestamp_now,
            )
            self._record_metric(metric)
            return rows, validation, metric

        except GoogleAPIError as e:
            execution_time_ms = round((time.perf_counter() - start_time) * 1000, 2)
            err_msg = f"BigQuery API Error: {str(e)}"
            self._record_metric(
                QueryExecutionMetric(
                    query_id=query_id,
                    user_question=self.guardrails.mask_text(user_question),
                    sql=self.guardrails.mask_text(sanitized_query),
                    validation_status="FAILED",
                    tables_accessed=validation.tables_accessed,
                    execution_time_ms=execution_time_ms,
                    rows_returned=0,
                    timestamp=timestamp_now,
                    error=err_msg,
                )
            )
            raise RuntimeError(err_msg) from e
        except Exception as e:
            execution_time_ms = round((time.perf_counter() - start_time) * 1000, 2)
            err_msg = f"Unexpected query execution error: {str(e)}"
            self._record_metric(
                QueryExecutionMetric(
                    query_id=query_id,
                    user_question=self.guardrails.mask_text(user_question),
                    sql=self.guardrails.mask_text(sanitized_query),
                    validation_status="FAILED",
                    tables_accessed=validation.tables_accessed,
                    execution_time_ms=execution_time_ms,
                    rows_returned=0,
                    timestamp=timestamp_now,
                    error=err_msg,
                )
            )
            raise RuntimeError(err_msg) from e

    def _record_metric(self, metric: QueryExecutionMetric) -> None:
        self.recent_metrics.insert(0, metric)
        if len(self.recent_metrics) > self._max_audit_logs:
            self.recent_metrics = self.recent_metrics[: self._max_audit_logs]

    def get_audit_history(self, limit: int = 50) -> List[QueryExecutionMetric]:
        return self.recent_metrics[:limit]
