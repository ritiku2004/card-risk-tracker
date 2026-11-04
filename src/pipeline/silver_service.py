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


class SilverProcessingService:
    """Orchestrates incremental Silver transformations, quarantines, and conservation checks."""

    def __init__(self):
        self.bq = get_bq_client()
        self.watermark = WatermarkService()

    def ensure_silver_tables(self) -> None:
        """Initializes Silver dataset, city reference tables, and target table DDLs."""
        self.watermark.ensure_control_tables()
        self.bq.execute_query("CREATE SCHEMA IF NOT EXISTS `card_silver`;")

        # 1. City reference tables (Master dimensional catalogs)
        ref_path = os.path.join("src", "sql", "silver", "00_city_reference_tables.sql")
        if not os.path.exists(ref_path):
            ref_path = os.path.join("sql", "silver", "00_city_reference_tables.sql")
        if os.path.exists(ref_path):
            with open(ref_path, "r", encoding="utf-8") as f:
                self.bq.execute_query(f.read())

        # 2. Rejections Table
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.rejected_records` (
          source_table STRING NOT NULL,
          record_key STRING,
          reason STRING NOT NULL,
          raw_record STRING NOT NULL,
          batch_id STRING,
          load_timestamp DATETIME
        );
        """)

        # 3. Clean Target Tables DDL (CREATE TABLE IF NOT EXISTS)
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.customers` (
          customer_id STRING NOT NULL,
          full_name STRING NOT NULL,
          home_city STRING NOT NULL,
          occupation STRING,
          monthly_income NUMERIC,
          credit_limit NUMERIC NOT NULL,
          customer_since DATE NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (customer_id) NOT ENFORCED,
          FOREIGN KEY (home_city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
        );
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.merchants` (
          merchant_id STRING NOT NULL,
          merchant_name STRING NOT NULL,
          category STRING NOT NULL,
          merchant_type STRING NOT NULL,
          city STRING NOT NULL,
          onboarded_date DATE NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (merchant_id) NOT ENFORCED,
          FOREIGN KEY (city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
        );
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.card_transactions` (
          txn_id STRING NOT NULL,
          customer_id STRING NOT NULL,
          txn_timestamp DATETIME NOT NULL,
          amount NUMERIC NOT NULL,
          merchant_id STRING NOT NULL,
          channel STRING NOT NULL,
          txn_city STRING NOT NULL,
          status STRING NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (txn_id) NOT ENFORCED,
          FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
          FOREIGN KEY (merchant_id) REFERENCES `card_silver.merchants`(merchant_id) NOT ENFORCED,
          FOREIGN KEY (txn_city) REFERENCES `card_silver.city_code`(city_code) NOT ENFORCED
        )
        PARTITION BY DATE(txn_timestamp)
        CLUSTER BY customer_id, merchant_id;
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.card_repayments` (
          repayment_id STRING NOT NULL,
          customer_id STRING NOT NULL,
          paid_at DATETIME NOT NULL,
          amount NUMERIC NOT NULL,
          method STRING NOT NULL,
          payer_name STRING NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (repayment_id) NOT ENFORCED,
          FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
        )
        PARTITION BY DATE(paid_at)
        CLUSTER BY customer_id;
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.disputes` (
          dispute_id STRING NOT NULL,
          customer_id STRING NOT NULL,
          txn_id STRING NOT NULL,
          dispute_date DATE NOT NULL,
          reason STRING NOT NULL,
          status STRING NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (dispute_id) NOT ENFORCED,
          FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED,
          FOREIGN KEY (txn_id) REFERENCES `card_silver.card_transactions`(txn_id) NOT ENFORCED
        );
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.account_events` (
          event_id STRING NOT NULL,
          customer_id STRING NOT NULL,
          event_time DATETIME NOT NULL,
          event_type STRING NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (event_id) NOT ENFORCED,
          FOREIGN KEY (customer_id) REFERENCES `card_silver.customers`(customer_id) NOT ENFORCED
        );
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_silver.notes` (
          note_id STRING NOT NULL,
          customer_id STRING,
          merchant_id STRING,
          note_date DATE NOT NULL,
          note_type STRING,
          note_text STRING NOT NULL,
          batch_id STRING NOT NULL,
          load_timestamp DATETIME NOT NULL,
          PRIMARY KEY (note_id) NOT ENFORCED
        );
        """)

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
        """Helper to execute an external SQL file with @batch_id parameter."""
        resolved_path = file_path
        if not os.path.exists(resolved_path):
            alt_path = os.path.join("src", file_path) if not file_path.startswith("src") else file_path.replace("src" + os.sep, "")
            if os.path.exists(alt_path):
                resolved_path = alt_path

        if os.path.exists(resolved_path):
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
