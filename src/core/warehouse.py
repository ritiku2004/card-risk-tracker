"""
src/warehouse/bq_client.py
Thread-safe BigQuery client wrapper ensuring parameterized SQL queries, 
consistent IST timezone handling, exponential backoff retries on transient errors,
and graceful error trapping.
"""

import os
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone, timedelta
from google.cloud import bigquery
from google.api_core.exceptions import GoogleAPIError, TooManyRequests, ServiceUnavailable, GatewayTimeout
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential, before_sleep_log

logger = logging.getLogger("card_risk.warehouse.bq_client")

# Standard IST timezone representation (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))

TRANSIENT_BQ_EXCEPTIONS = (
    TooManyRequests,
    ServiceUnavailable,
    GatewayTimeout,
    TimeoutError,
    ConnectionError,
)


def resolve_project_id(explicit_id: Optional[str] = None) -> Optional[str]:
    """Resolves GCP project ID, filtering out unreplaced placeholders and querying default credentials."""
    candidates = [
        explicit_id,
        os.environ.get("GCP_PROJECT_ID"),
        os.environ.get("GOOGLE_CLOUD_PROJECT"),
        os.environ.get("GCLOUD_PROJECT"),
    ]
    resolved = None
    for c in candidates:
        if c:
            clean = c.strip().strip('"\'')
            if clean and clean.lower() not in ("your_gcp_project_id", "your-gcp-project-id", "unset", "none"):
                resolved = clean
                break

    if not resolved:
        try:
            from google.cloud import bigquery
            bq_client = bigquery.Client()
            client_project = bq_client.project
            if client_project and client_project.lower() not in ("your_gcp_project_id", "your-gcp-project-id", "unset", "none"):
                resolved = client_project
        except Exception:
            pass

    if resolved:
        # Keep os.environ in sync so downstream Google libraries (google.genai, vertexai)
        # do not pick up stale or placeholder project IDs.
        os.environ["GCP_PROJECT_ID"] = resolved
        os.environ["GOOGLE_CLOUD_PROJECT"] = resolved

    return resolved


class BigQueryWarehouseClient:
    """
    Standard BigQuery client for Card Risk Tracker.
    Centralizes client initialization, dataset configuration, query execution,
    and automatic retries on transient network/service faults.
    """

    def __init__(self, project_id: Optional[str] = None):
        self.project_id = resolve_project_id(project_id)
        self.ist_tz = IST
        try:
            self.client = bigquery.Client(project=self.project_id) if self.project_id else bigquery.Client()
            if self.client:
                self.project_id = self.client.project
        except Exception as e:
            logger.error(f"Failed to initialize BigQuery client: {e}")
            self.client = None

    @retry(
        retry=retry_if_exception_type(TRANSIENT_BQ_EXCEPTIONS),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def execute_query(
        self,
        query: str,
        parameters: Optional[List[bigquery.ScalarQueryParameter]] = None,
        timeout: int = 60,
    ) -> List[Dict[str, Any]]:
        """
        Executes a parameterized SQL query with automatic retries on transient errors.
        Returns results as a list of dicts with clean JSON-compatible types.
        """
        if not self.client:
            raise RuntimeError("BigQuery client is not initialized. Ensure GCP credentials or ADC are configured.")

        job_config = bigquery.QueryJobConfig()
        if parameters:
            job_config.query_parameters = parameters

        try:
            query_job = self.client.query(query, job_config=job_config, timeout=timeout)
            results = query_job.result()
            rows = []
            for row in results:
                row_dict = {}
                for key, val in row.items():
                    # Handle datetimes and dates for clean JSON serialization
                    if hasattr(val, "isoformat"):
                        row_dict[key] = val.isoformat()
                    # Handle BigQuery Decimal/Numeric types
                    elif hasattr(val, "as_tuple"):
                        row_dict[key] = float(val)
                    else:
                        row_dict[key] = val
                rows.append(row_dict)
            return rows
        except GoogleAPIError as e:
            logger.error(f"BigQuery query error: {e}\nQuery: {query}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error executing query: {e}")
            raise

    @retry(
        retry=retry_if_exception_type(TRANSIENT_BQ_EXCEPTIONS),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    def execute_dml(
        self,
        query: str,
        parameters: Optional[List[bigquery.ScalarQueryParameter]] = None,
        timeout: int = 60,
    ) -> int:
        """
        Executes a DML / DDL statement with automatic retries on transient errors.
        Returns affected row count if available, else 0.
        """
        if not self.client:
            raise RuntimeError("BigQuery client is not initialized.")

        job_config = bigquery.QueryJobConfig()
        if parameters:
            job_config.query_parameters = parameters

        try:
            job = self.client.query(query, job_config=job_config, timeout=timeout)
            job.result()
            return job.num_dml_affected_rows or 0
        except GoogleAPIError as e:
            logger.error(f"BigQuery DML error: {e}\nQuery: {query}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error executing DML: {e}")
            raise

    def get_current_ist_timestamp(self) -> str:
        """Returns current Indian Standard Time wall-clock timestamp string."""
        return datetime.now(self.ist_tz).strftime("%Y-%m-%d %H:%M:%S")


# Global singleton instance
_bq_client_instance: Optional[BigQueryWarehouseClient] = None


def get_bq_client() -> BigQueryWarehouseClient:
    """Returns the singleton BigQuery client."""
    global _bq_client_instance
    if _bq_client_instance is None:
        _bq_client_instance = BigQueryWarehouseClient()
    return _bq_client_instance
