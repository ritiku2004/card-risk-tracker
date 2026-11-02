"""
src/warehouse/bq_client.py
Thread-safe BigQuery client wrapper ensuring parameterized SQL queries, 
consistent IST timezone handling, and graceful error trapping.
"""

import os
import logging
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone, timedelta
from google.cloud import bigquery
from google.api_core.exceptions import GoogleAPIError

logger = logging.getLogger("card_risk.warehouse.bq_client")

# Standard IST timezone representation (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))


class BigQueryWarehouseClient:
    """
    Standard BigQuery client for Card Risk Tracker.
    Centralizes client initialization, dataset configuration, and query execution.
    """

    def __init__(self, project_id: Optional[str] = None):
        self.project_id = project_id or os.environ.get("GCP_PROJECT_ID")
        self.ist_tz = IST
        try:
            self.client = bigquery.Client(project=self.project_id) if self.project_id else bigquery.Client()
        except Exception as e:
            logger.error(f"Failed to initialize BigQuery client: {e}")
            self.client = None

    def execute_query(
        self,
        query: str,
        parameters: Optional[List[bigquery.ScalarQueryParameter]] = None,
        timeout: int = 60,
    ) -> List[Dict[str, Any]]:
        """
        Executes a parameterized SQL query and returns results as a list of dicts.
        Ensures dates, datetimes, and decimals serialize cleanly into JSON-compatible formats.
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
