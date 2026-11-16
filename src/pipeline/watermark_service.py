"""
src/pipeline/watermark_service.py
Control Plane and State Watermark Service for Card Risk Tracker.
Maintains state in BigQuery:
  - card_bronze.gcs_ingestion_log (File-level ledger with ETag and GCS generation IDs)
  - card_bronze.pipeline_watermark (Entity-level watermark and BR-4 conservation tracking)
"""

import os
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client

logger = logging.getLogger("card_risk.pipeline.watermark")
IST = timezone(timedelta(hours=5, minutes=30))


class WatermarkService:
    """Manages BigQuery-backed state tracking and idempotency ledgers."""

    def __init__(self):
        self.bq = get_bq_client()

    def get_ist_now(self) -> str:
        """Returns formatted string of current timestamp in Asia/Kolkata."""
        return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    def ensure_control_tables(self) -> None:
        """Creates gcs_ingestion_log and pipeline_watermark if not present."""
        self.bq.execute_query("CREATE SCHEMA IF NOT EXISTS `card_bronze`;")
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.gcs_ingestion_log` (
          file_uri STRING NOT NULL OPTIONS(description = 'Full GCS URI of the ingested object'),
          file_name STRING NOT NULL OPTIONS(description = 'Base filename of the GCS object'),
          entity_type STRING NOT NULL OPTIONS(description = 'Mapped entity: customers, merchants, transactions, etc.'),
          file_etag STRING NOT NULL OPTIONS(description = 'GCS object ETag / MD5 checksum'),
          gcs_generation_id INT64 NOT NULL OPTIONS(description = 'Monotonically increasing GCS object generation number'),
          file_size_bytes INT64 NOT NULL OPTIONS(description = 'Size of file in bytes'),
          gcs_updated_time TIMESTAMP NOT NULL OPTIONS(description = 'GCS object updated_time in UTC'),
          batch_id STRING NOT NULL OPTIONS(description = 'Unified batch identifier (B_YYMMDD_HHMM)'),
          status STRING NOT NULL OPTIONS(description = 'Execution state: PENDING, INGESTED, SKIPPED, FAILED'),
          row_count INT64 OPTIONS(description = 'Number of raw records extracted into Bronze'),
          error_message STRING OPTIONS(description = 'Failure details if status is FAILED'),
          ingested_at DATETIME NOT NULL OPTIONS(description = 'Ingestion timestamp in Indian Standard Time')
        )
        PARTITION BY DATE(ingested_at);
        """)

        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.pipeline_watermark` (
          entity_name STRING NOT NULL OPTIONS(description = 'Entity or pipeline stage identifier'),
          last_batch_id STRING NOT NULL OPTIONS(description = 'Most recent successfully processed Batch ID'),
          last_high_watermark_timestamp DATETIME OPTIONS(description = 'High-watermark event timestamp'),
          cumulative_rows_bronze INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Cumulative records ingested into Bronze'),
          cumulative_rows_silver INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Cumulative valid records appended to Silver'),
          cumulative_rows_rejected INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Cumulative invalid records quarantined'),
          last_discrepancy_count INT64 DEFAULT 0 NOT NULL OPTIONS(description = 'Conservation discrepancy count (must be 0)'),
          updated_at DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time when state was updated'),
          PRIMARY KEY (entity_name) NOT ENFORCED
        );
        """)

        # Self-healing reconciliation: if cumulative_rows_bronze was inflated by same-batch accumulation, align to true physical table row count
        try:
            self.bq.execute_query("""
            UPDATE `card_bronze.pipeline_watermark` pwm
            SET cumulative_rows_bronze = (
              CASE pwm.entity_name
                WHEN 'card_transactions' THEN (SELECT COUNT(1) FROM `card_bronze.card_transactions`)
                WHEN 'customers' THEN (SELECT COUNT(1) FROM `card_bronze.customers`)
                WHEN 'merchants' THEN (SELECT COUNT(1) FROM `card_bronze.merchants`)
                WHEN 'card_repayments' THEN (SELECT COUNT(1) FROM `card_bronze.card_repayments`)
                WHEN 'disputes' THEN (SELECT COUNT(1) FROM `card_bronze.disputes`)
                WHEN 'account_events' THEN (SELECT COUNT(1) FROM `card_bronze.account_events`)
                WHEN 'notes' THEN (SELECT COUNT(1) FROM `card_bronze.notes_raw`)
                ELSE pwm.cumulative_rows_bronze
              END
            )
            WHERE pwm.entity_name IN (
              'card_transactions', 'customers', 'merchants', 'card_repayments',
              'disputes', 'account_events', 'notes'
            );
            """)
        except Exception:
            pass

        logger.info("Watermark and ingestion log control tables ensured in card_bronze.")

    def get_ingested_files_map(self) -> Dict[str, Dict[str, Any]]:
        """
        Retrieves already processed files from card_bronze.gcs_ingestion_log.
        Returns a dict mapping file_uri -> {generation: int, etag: str, status: str}.
        """
        self.ensure_control_tables()
        query = """
        SELECT file_uri, gcs_generation_id, file_etag, status, batch_id, ingested_at
        FROM `card_bronze.gcs_ingestion_log`
        WHERE status = 'INGESTED'
        """
        try:
            rows = self.bq.execute_query(query)
            return {
                r["file_uri"]: {
                    "generation": r["gcs_generation_id"],
                    "etag": r["file_etag"],
                    "status": r["status"],
                    "batch_id": r["batch_id"],
                    "ingested_at": r["ingested_at"],
                }
                for r in rows
            }
        except Exception as e:
            logger.warning(f"Unable to read gcs_ingestion_log: {e}. Defaulting to empty ledger.")
            return {}

    def record_file_ingestion(
        self,
        file_uri: str,
        file_name: str,
        entity_type: str,
        file_etag: str,
        gcs_generation_id: int,
        file_size_bytes: int,
        gcs_updated_time: str,
        batch_id: str,
        status: str,
        row_count: int = 0,
        error_message: Optional[str] = None,
    ) -> None:
        """Appends an ingestion event record into card_bronze.gcs_ingestion_log."""
        self.ensure_control_tables()
        query = """
        INSERT INTO `card_bronze.gcs_ingestion_log` (
          file_uri, file_name, entity_type, file_etag, gcs_generation_id,
          file_size_bytes, gcs_updated_time, batch_id, status, row_count,
          error_message, ingested_at
        ) VALUES (
          @file_uri, @file_name, @entity_type, @file_etag, @gcs_generation_id,
          @file_size_bytes, TIMESTAMP(@gcs_updated_time), @batch_id, @status, @row_count,
          @error_message, DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata')
        )
        """
        params = [
            bigquery.ScalarQueryParameter("file_uri", "STRING", file_uri),
            bigquery.ScalarQueryParameter("file_name", "STRING", file_name),
            bigquery.ScalarQueryParameter("entity_type", "STRING", entity_type),
            bigquery.ScalarQueryParameter("file_etag", "STRING", file_etag),
            bigquery.ScalarQueryParameter("gcs_generation_id", "INT64", int(gcs_generation_id)),
            bigquery.ScalarQueryParameter("file_size_bytes", "INT64", int(file_size_bytes)),
            bigquery.ScalarQueryParameter("gcs_updated_time", "STRING", gcs_updated_time),
            bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id),
            bigquery.ScalarQueryParameter("status", "STRING", status),
            bigquery.ScalarQueryParameter("row_count", "INT64", int(row_count)),
            bigquery.ScalarQueryParameter("error_message", "STRING", error_message or ""),
        ]
        self.bq.execute_query(query, parameters=params)

    def update_pipeline_watermark(
        self,
        entity_name: str,
        batch_id: str,
        rows_bronze: int,
        rows_silver: int,
        rows_rejected: int,
        discrepancy: int,
        high_watermark_ts: Optional[str] = None,
    ) -> None:
        """Upserts watermark metrics for an entity stage into card_bronze.pipeline_watermark."""
        self.ensure_control_tables()
        merge_query = """
        MERGE INTO `card_bronze.pipeline_watermark` target
        USING (
          SELECT 
            @entity_name AS entity_name,
            @batch_id AS last_batch_id,
            @rows_bronze AS rows_bronze,
            @rows_silver AS rows_silver,
            @rows_rejected AS rows_rejected,
            @discrepancy AS last_discrepancy_count,
            DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata') AS updated_at
        ) source
        ON target.entity_name = source.entity_name
        WHEN MATCHED AND target.last_batch_id = source.last_batch_id THEN
          -- Same batch progressing through stages (Bronze -> Silver -> Gold):
          -- Keep bronze count fixed, update silver, rejected and discrepancy metrics.
          UPDATE SET 
            cumulative_rows_silver = source.rows_silver,
            cumulative_rows_rejected = source.rows_rejected,
            last_discrepancy_count = source.last_discrepancy_count,
            updated_at = source.updated_at
        WHEN MATCHED AND target.last_batch_id != source.last_batch_id THEN
          -- New delta batch arriving: accumulate records into running cumulative total
          UPDATE SET 
            last_batch_id = source.last_batch_id,
            cumulative_rows_bronze = target.cumulative_rows_bronze + source.rows_bronze,
            cumulative_rows_silver = target.cumulative_rows_silver + source.rows_silver,
            cumulative_rows_rejected = target.cumulative_rows_rejected + source.rows_rejected,
            last_discrepancy_count = source.last_discrepancy_count,
            updated_at = source.updated_at
        WHEN NOT MATCHED THEN
          INSERT (
            entity_name, last_batch_id, cumulative_rows_bronze, cumulative_rows_silver,
            cumulative_rows_rejected, last_discrepancy_count, updated_at
          )
          VALUES (
            source.entity_name, source.last_batch_id, source.rows_bronze, source.rows_silver,
            source.rows_rejected, source.last_discrepancy_count, source.updated_at
          );
        """
        params = [
            bigquery.ScalarQueryParameter("entity_name", "STRING", entity_name),
            bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id),
            bigquery.ScalarQueryParameter("rows_bronze", "INT64", int(rows_bronze)),
            bigquery.ScalarQueryParameter("rows_silver", "INT64", int(rows_silver)),
            bigquery.ScalarQueryParameter("rows_rejected", "INT64", int(rows_rejected)),
            bigquery.ScalarQueryParameter("discrepancy", "INT64", int(discrepancy)),
        ]
        self.bq.execute_query(merge_query, parameters=params)

    def get_pipeline_summary(self) -> Dict[str, Any]:
        """Returns consolidated pipeline metrics for the frontend UI dashboard."""
        self.ensure_control_tables()
        summary = {
            "last_batch_id": "None",
            "last_updated_at": "N/A",
            "bronze_count": 0,
            "silver_count": 0,
            "rejected_count": 0,
            "open_alerts": 0,
            "total_alerts": 0,
            "agent_runs_count": 0,
            "discrepancies": 0,
        }

        # 1. Query watermark table if populated
        watermark_has_data = False
        try:
            wm_rows = self.bq.execute_query("""
                SELECT 
                  MAX(last_batch_id) AS last_batch_id,
                  FORMAT_DATETIME('%Y-%m-%d %H:%M:%S IST', MAX(updated_at)) AS last_updated_at,
                  SUM(cumulative_rows_bronze) AS bronze_count,
                  SUM(cumulative_rows_silver) AS silver_count,
                  SUM(cumulative_rows_rejected) AS rejected_count,
                  SUM(last_discrepancy_count) AS discrepancies
                FROM `card_bronze.pipeline_watermark`
            """)
            if wm_rows and wm_rows[0].get("last_batch_id"):
                r = wm_rows[0]
                summary["last_batch_id"] = r.get("last_batch_id") or "None"
                summary["last_updated_at"] = r.get("last_updated_at") or "N/A"
                summary["bronze_count"] = int(r.get("bronze_count") or 0)
                summary["silver_count"] = int(r.get("silver_count") or 0)
                summary["rejected_count"] = int(r.get("rejected_count") or 0)
                summary["discrepancies"] = int(r.get("discrepancies") or 0)
                watermark_has_data = True
        except Exception:
            pass

        # 2. If watermark table is empty or bronze_count is 0, query actual BigQuery tables for full inventory
        if not watermark_has_data or summary["bronze_count"] == 0:
            try:
                live_rows = self.bq.execute_query("""
                SELECT 
                  COALESCE(
                    (SELECT MAX(batch_id) FROM `card_silver.card_transactions`),
                    (SELECT MAX(batch_id) FROM `card_bronze.card_transactions`),
                    (SELECT MAX(batch_id) FROM `card_bronze.gcs_ingestion_log`),
                    'None'
                  ) AS last_batch_id,
                  COALESCE(
                    (SELECT FORMAT_DATETIME('%Y-%m-%d %H:%M:%S IST', MAX(load_timestamp)) FROM `card_silver.card_transactions`),
                    (SELECT FORMAT_DATETIME('%Y-%m-%d %H:%M:%S IST', MAX(load_timestamp)) FROM `card_bronze.card_transactions`),
                    (SELECT FORMAT_DATETIME('%Y-%m-%d %H:%M:%S IST', MAX(ingested_at)) FROM `card_bronze.gcs_ingestion_log`),
                    'N/A'
                  ) AS last_updated_at,
                  (
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.card_transactions`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.customers`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.merchants`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.card_repayments`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.disputes`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.account_events`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_bronze.notes_raw`), 0)
                  ) AS bronze_count,
                  (
                    COALESCE((SELECT COUNT(1) FROM `card_silver.card_transactions`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_silver.customers`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_silver.merchants`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_silver.card_repayments`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_silver.disputes`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_silver.account_events`), 0) +
                    COALESCE((SELECT COUNT(1) FROM `card_silver.notes`), 0)
                  ) AS silver_count,
                  (SELECT COUNT(1) FROM `card_silver.rejected_records`) AS rejected_count
                """)
                if live_rows:
                    r = live_rows[0]
                    if summary["last_batch_id"] == "None" or not summary["last_batch_id"]:
                        summary["last_batch_id"] = r.get("last_batch_id") or "None"
                    if summary["last_updated_at"] == "N/A" or not summary["last_updated_at"]:
                        summary["last_updated_at"] = r.get("last_updated_at") or "N/A"
                    if summary["bronze_count"] == 0:
                        summary["bronze_count"] = int(r.get("bronze_count") or 0)
                    if summary["silver_count"] == 0:
                        summary["silver_count"] = int(r.get("silver_count") or 0)
                    if summary["rejected_count"] == 0:
                        summary["rejected_count"] = int(r.get("rejected_count") or 0)
            except Exception as e:
                logger.debug(f"Direct table count fallback error: {e}")

        # 3. Query alerts count
        try:
            alert_rows = self.bq.execute_query("""
                SELECT 
                  COUNT(1) AS total_alerts,
                  COUNTIF(status = 'OPEN') AS open_alerts
                FROM `card_gold.alerts`
            """)
            if alert_rows:
                summary["total_alerts"] = int(alert_rows[0].get("total_alerts") or 0)
                summary["open_alerts"] = int(alert_rows[0].get("open_alerts") or 0)
        except Exception:
            pass

        # 4. Query agent runs count
        try:
            runs_rows = self.bq.execute_query("""
                SELECT COUNT(DISTINCT alert_id) AS investigated_count
                FROM `card_gold.agent_runs`
                WHERE recommendation != 'FAILED'
            """)
            if runs_rows:
                summary["agent_runs_count"] = int(runs_rows[0].get("investigated_count") or 0)
        except Exception:
            pass

        return summary
