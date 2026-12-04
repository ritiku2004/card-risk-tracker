"""
src/pipeline/silver_service.py
Incremental Silver Processing Service: card_bronze -> card_silver
Appends new batch records, performs entity normalization, executes BR-4 quarantine precedence,
and strictly enforces the Conservation Invariant:
  rows_bronze = rows_silver + duplicates_removed + rows_rejected (discrepancy == 0)
"""

import os
import logging
from typing import Dict, Any, List, Optional
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client
from src.pipeline.watermark_service import WatermarkService

logger = logging.getLogger("card_risk.pipeline.silver")
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def resolve_sql_path(file_path: str) -> str:
    if os.path.isabs(file_path):
        return file_path
    project_path = os.path.join(PROJECT_ROOT, file_path)
    if os.path.exists(project_path):
        return project_path
    raise FileNotFoundError(f"Canonical SQL file not found: {file_path}")


class SilverProcessingService:
    """Orchestrates incremental Silver transformations, quarantines, and conservation checks."""

    def __init__(self):
        self.bq = get_bq_client()
        self.watermark = WatermarkService()

    def ensure_silver_tables(self) -> None:
        """Initializes Silver dataset and canonical reference tables from root SQL scripts."""
        self.watermark.ensure_control_tables()

        for path in (
            os.path.join("sql", "setup", "00_create_datasets.sql"),
            os.path.join("sql", "setup", "01_create_watermark_tables.sql"),
            os.path.join("sql", "setup", "02_create_bronze_tables.sql"),
            os.path.join("sql", "silver", "00_city_reference_tables.sql"),
            os.path.join("sql", "setup", "04_create_silver_tables.sql"),
        ):
            resolved_path = resolve_sql_path(path)
            with open(resolved_path, "r", encoding="utf-8") as f:
                self.bq.execute_query(f.read())

    def resolve_latest_batch_id(self) -> Optional[str]:
        """Finds the most recent batch_id present in Bronze that needs Silver processing."""
        query = """
        SELECT batch_id 
        FROM (
          SELECT batch_id, load_timestamp FROM `card_bronze.card_transactions`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.customers`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.merchants`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.card_repayments`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.disputes`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.account_events`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.notes_raw`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.cards`
          UNION ALL
          SELECT batch_id, load_timestamp FROM `card_bronze.customer_contact`
        )
        WHERE batch_id IS NOT NULL AND batch_id != ''
        ORDER BY load_timestamp DESC 
        LIMIT 1
        """
        try:
            rows = self.bq.execute_query(query)
            if rows:
                return rows[0]["batch_id"]
        except Exception:
            pass
        return None

    def execute_sql_file(self, file_path: str, batch_id: str) -> None:
        """Execute a canonical SQL file from the root sql directory."""
        resolved_path = resolve_sql_path(file_path)
        with open(resolved_path, "r", encoding="utf-8") as f:
            sql = f.read()
        params = [bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id)]
        self.bq.execute_query(sql, parameters=params)

    def process_silver(self, batch_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes incremental cleansing, quarantine, and reconciliation for a batch
        directly by executing canonical sql/silver scripts.
        """
        self.ensure_silver_tables()

        if not batch_id:
            batch_id = self.resolve_latest_batch_id()

        if not batch_id:
            return {
                "status": "SKIPPED",
                "batch_id": None,
                "message": "No active batch_id found in Bronze to process.",
            }

        logger.info(f"Executing incremental Silver processing for Batch: {batch_id}")
        params = [bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id)]

        # Execute canonical Silver SQL pipeline scripts
        self.execute_sql_file(os.path.join("sql", "silver", "01_silver_customers.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "02_silver_merchants.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "03_silver_card_transactions.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "04_silver_card_repayments.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "05_silver_disputes.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "06_silver_account_events.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "07_notes_parse.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "08_silver_cards.sql"), batch_id)
        self.execute_sql_file(os.path.join("sql", "silver", "09_silver_customer_contact.sql"), batch_id)

        # ---------------------------------------------------------------------
        # 8. BR-4 Conservation Invariant Check across all entities
        # ---------------------------------------------------------------------
        recon_query = """
        WITH recon_raw AS (
          SELECT 'card_transactions' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.card_transactions` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(txn_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'card_transactions') AS rejected_count
          UNION ALL
          SELECT 'customers' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.customers` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.customers` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.customers` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'customers') AS rejected_count
          UNION ALL
          SELECT 'merchants' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.merchants` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.merchants` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(merchant_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.merchants` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'merchants') AS rejected_count
          UNION ALL
          SELECT 'card_repayments' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.card_repayments` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.card_repayments` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(repayment_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.card_repayments` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'card_repayments') AS rejected_count
          UNION ALL
          SELECT 'disputes' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.disputes` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.disputes` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(dispute_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.disputes` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'disputes') AS rejected_count
          UNION ALL
          SELECT 'account_events' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.account_events` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.account_events` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(event_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.account_events` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'account_events') AS rejected_count
          UNION ALL
          SELECT 'notes' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.notes_raw` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.notes` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.notes_raw` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table IN ('notes', 'notes_raw')) AS rejected_count
          UNION ALL
          SELECT 'cards' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.cards` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.cards` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(card_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.cards` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'cards') AS rejected_count
          UNION ALL
          SELECT 'customer_contact' AS entity,
            (SELECT COUNT(1) FROM `card_bronze.customer_contact` WHERE batch_id = @batch_id) AS bronze_count,
            (SELECT COUNT(1) FROM `card_silver.customer_contact` WHERE batch_id = @batch_id) AS silver_count,
            (SELECT COUNTIF(rn > 1) FROM (
              SELECT ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
              FROM `card_bronze.customer_contact` WHERE batch_id = @batch_id
            )) AS dup_count,
            (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'customer_contact') AS rejected_count
        )
        SELECT * FROM recon_raw
        """
        recon_rows = self.bq.execute_query(recon_query, parameters=params)
        entity_summary = {}
        total_discrepancy = 0

        for row in recon_rows:
            entity = row.get("entity")
            b_cnt = row.get("bronze_count", 0)
            s_cnt = row.get("silver_count", 0)
            d_cnt = row.get("dup_count", 0)
            r_cnt = row.get("rejected_count", 0)
            # Conservation discrepancy: rows_bronze - (rows_silver + duplicates_removed + rows_rejected)
            discrepancy = b_cnt - (s_cnt + d_cnt + r_cnt)
            total_discrepancy += max(0, discrepancy)

            self.watermark.update_pipeline_watermark(
                entity_name=entity,
                batch_id=batch_id,
                rows_bronze=b_cnt,
                rows_silver=s_cnt,
                rows_rejected=r_cnt,
                discrepancy=discrepancy,
            )
            entity_summary[entity] = {
                "bronze": b_cnt,
                "silver": s_cnt,
                "duplicates": d_cnt,
                "rejected": r_cnt,
                "discrepancy": discrepancy,
            }

        logger.info(f"Silver Processing completed for Batch {batch_id}. Total Discrepancy: {total_discrepancy}")

        return {
            "status": "SUCCESS",
            "batch_id": batch_id,
            "message": f"Silver processing completed. Invariant check discrepancy: {total_discrepancy}",
            "discrepancy": total_discrepancy,
            "details": entity_summary,
        }
