"""
src/pipeline/gold_service.py
Gold Layer Service: Marts Aggregations, Risk Rules & Alert Generation.
Refreshes analytical profiles/marts, evaluates rules R1-R4,
and appends new alerts non-destructively to card_gold.alerts without resetting IDs.
"""

import os
import logging
from typing import Dict, Any, List, Optional
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client

logger = logging.getLogger("card_risk.pipeline.gold")
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def resolve_sql_path(file_path: str) -> str:
    if os.path.isabs(file_path):
        return file_path
    project_path = os.path.join(PROJECT_ROOT, file_path)
    if os.path.exists(project_path):
        return project_path
    raise FileNotFoundError(f"Canonical SQL file not found: {file_path}")


class GoldAlertService:
    """Manages Gold dataset marts, fraud rule evaluation, and incremental alert generation."""

    def __init__(self):
        self.bq = get_bq_client()

    def ensure_gold_tables(self) -> None:
        """Ensures datasets and Gold table DDL exist from canonical SQL."""
        for setup_path in (
            os.path.join("sql", "setup", "00_create_datasets.sql"),
            os.path.join("sql", "setup", "01_create_watermark_tables.sql"),
            os.path.join("sql", "setup", "02_create_bronze_tables.sql"),
            os.path.join("sql", "silver", "00_city_reference_tables.sql"),
            os.path.join("sql", "setup", "04_create_silver_tables.sql"),
            os.path.join("sql", "setup", "03_create_gold_tables.sql"),
        ):
            resolved_path = resolve_sql_path(setup_path)
            with open(resolved_path, "r", encoding="utf-8") as f:
                self.bq.execute_query(f.read())

    def execute_sql_file(self, file_path: str, batch_id: str) -> None:
        """Execute a canonical SQL file from the root sql directory."""
        resolved_path = resolve_sql_path(file_path)
        with open(resolved_path, "r", encoding="utf-8") as f:
            sql = f.read()
        params = [bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id)]
        self.bq.execute_query(sql, parameters=params)

    def process_gold(self, batch_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Refreshes Gold marts and appends newly triggered alerts.
        """
        self.ensure_gold_tables()

        if not batch_id:
            # Fallback to latest batch in Silver
            rows = self.bq.execute_query("SELECT batch_id FROM `card_silver.card_transactions` ORDER BY load_timestamp DESC LIMIT 1")
            batch_id = rows[0]["batch_id"] if rows else "B_MANUAL"

        logger.info(f"Executing Gold Marts and Rule Evaluation for Batch: {batch_id}")
        params = [bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id)]

        # 1. Refresh Customer Profile (BR-5)
        self.execute_sql_file("sql/gold/01_customer_profile.sql", batch_id)

        # 2. Refresh Monthly Card Summary (BR-5)
        self.execute_sql_file("sql/gold/02_monthly_card_summary.sql", batch_id)

        # 3. Refresh Merchant Fraud Links (BR-5)
        self.execute_sql_file("sql/gold/03_merchant_fraud_links.sql", batch_id)

        # 4. Sync Rule Config (BR-6)
        rule_cfg_path = os.path.join(PROJECT_ROOT, "config", "rule_config.csv")
        if os.path.exists(rule_cfg_path) and os.path.getsize(rule_cfg_path) > 0:
            try:
                from sql.gold.load_rule_config import sync_rule_config
                sync_rule_config(csv_path=rule_cfg_path, batch_id=batch_id)
            except Exception as e:
                logger.warning(f"Could not load rule config from python script: {e}. Falling back to SQL seed.")
                self.execute_sql_file("sql/gold/04_seed_rule_config.sql", batch_id)
        else:
            self.execute_sql_file("sql/gold/04_seed_rule_config.sql", batch_id)

        # 5. Refresh Rule Candidate Views (R1 to R4)
        self.execute_sql_file("sql/gold/05_rule_r1_spend_spike.sql", batch_id)
        self.execute_sql_file("sql/gold/06_rule_r2_two_cities.sql", batch_id)
        self.execute_sql_file("sql/gold/07_rule_r3_repeat_disputes.sql", batch_id)
        self.execute_sql_file("sql/gold/08_rule_r4_overpayment.sql", batch_id)

        # 6. Incremental Alert Append via canonical SQL
        self.execute_sql_file("sql/gold/09_generate_alerts.sql", batch_id)

        # 7. BR-4 Generate Scalable Data Quality Report Table
        self.execute_sql_file("sql/gold/10_dq_report.sql", batch_id)

        # 8. Operational Views for Latest Batch & Trends
        self.execute_sql_file("sql/gold/11_dq_views.sql", batch_id)

        # Query stats
        stat_rows = self.bq.execute_query("""
            SELECT 
              COUNT(1) AS total_alerts,
              COUNTIF(status = 'OPEN') AS open_alerts,
              COUNTIF(batch_id = @batch_id) AS new_alerts
            FROM `card_gold.alerts`
        """, parameters=params)

        total_alerts = stat_rows[0]["total_alerts"] if stat_rows else 0
        open_alerts = stat_rows[0]["open_alerts"] if stat_rows else 0
        new_alerts = stat_rows[0]["new_alerts"] if stat_rows else 0

        logger.info(f"Gold processing finished. Total Alerts: {total_alerts}, Open: {open_alerts}, New in Batch: {new_alerts}")

        return {
            "status": "SUCCESS",
            "batch_id": batch_id,
            "message": f"Gold marts rebuilt and alert rules evaluated. New alerts: {new_alerts}, Total alerts: {total_alerts}",
            "new_alerts": new_alerts,
            "open_alerts": open_alerts,
            "total_alerts": total_alerts,
        }
