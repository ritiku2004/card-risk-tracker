"""
src/pipeline/bronze_service.py
Delta Ingestion Service: GCS -> card_bronze.*
Detects new or modified files in GCS, tracks them in gcs_ingestion_log,
and appends raw records with unified BATCH_ID and IST load_timestamp.
"""

import os
import re
import yaml
import logging
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone, timedelta
from google.cloud import storage, bigquery
from src.warehouse.bq_client import get_bq_client
from src.pipeline.watermark_service import WatermarkService

logger = logging.getLogger("card_risk.pipeline.bronze")
IST = timezone(timedelta(hours=5, minutes=30))

ENTITY_MAPPING = [
    (r"customers.*\.csv$", "customers", "card_bronze.customers"),
    (r"merchants.*\.csv$", "merchants", "card_bronze.merchants"),
    (r"(?:card_transactions|transactions).*\.csv$", "card_transactions", "card_bronze.card_transactions"),
    (r"(?:card_repayments|repayments).*\.csv$", "card_repayments", "card_bronze.card_repayments"),
    (r"disputes.*\.csv$", "disputes", "card_bronze.disputes"),
    (r"(?:account_events|events).*\.csv$", "account_events", "card_bronze.account_events"),
    (r"notes/.*\.txt$", "notes", "card_bronze.notes_raw"),
    (r"note_.*\.txt$", "notes", "card_bronze.notes_raw"),
]

# Standard string column definitions for raw Bronze tables
ENTITY_COLUMNS = {
    "customers": [
        "customer_id", "full_name", "home_city", "occupation",
        "monthly_income", "credit_limit", "customer_since"
    ],
    "merchants": [
        "merchant_id", "merchant_name", "category",
        "merchant_type", "city", "onboarded_date"
    ],
    "card_transactions": [
        "txn_id", "customer_id", "txn_timestamp", "amount",
        "merchant_id", "channel", "txn_city", "status"
    ],
    "card_repayments": [
        "repayment_id", "customer_id", "paid_at", "amount",
        "method", "payer_name"
    ],
    "disputes": [
        "dispute_id", "customer_id", "txn_id", "dispute_date",
        "reason", "status"
    ],
    "account_events": [
        "event_id", "customer_id", "event_time", "event_type"
    ],
}


class BronzeIngestionService:
    """Manages incremental and delta ingestion from GCS into card_bronze."""

    def __init__(self, config_path: str = "config/project_config.yaml"):
        self.bq = get_bq_client()
        self.watermark = WatermarkService()
        self.config = self._load_config(config_path)

        gcs_cfg = self.config.get("gcs", {})
        self.bucket_name = os.environ.get("GCS_BUCKET", gcs_cfg.get("bucket_name", "prj-imp-act-fraud-fraud-data"))
        self.raw_prefix = os.environ.get("GCS_RAW_PREFIX", gcs_cfg.get("raw_prefix", "raw_data"))

        self.storage_client = None

    def _load_config(self, path: str) -> Dict[str, Any]:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        return {}

    def generate_batch_id(self) -> str:
        """Generates an IST timestamped batch identifier: B_YYMMDD_HHMM."""
        now_ist = datetime.now(IST)
        return f"B_{now_ist.strftime('%y%m%d_%H%M')}"

    def classify_blob(self, blob_name: str, blob=None) -> Optional[tuple]:
        """
        Maps GCS blob to entity type and target BigQuery table.
        Uses a two-tier strategy:
          Tier 1: Filename regex pattern matching (e.g. customers*.csv, transactions*.csv)
          Tier 2: Content/Header Schema Fingerprinting (reads first row of CSV for arbitrary names like abc.csv)
        """
        # Tier 1: Fast filename matching
        for pattern, entity_type, table_id in ENTITY_MAPPING:
            if re.search(pattern, blob_name, re.IGNORECASE):
                return entity_type, table_id

        # Tier 2: Schema / Content Fingerprinting for custom or arbitrary filenames (e.g. abc.csv)
        if blob:
            try:
                # If text note
                if blob_name.endswith(".txt") or "/notes/" in blob_name:
                    content_preview = blob.download_as_bytes(start=0, end=1024).decode("utf-8", errors="ignore").lower()
                    if "customer id:" in content_preview or "merchant id:" in content_preview or "---" in content_preview:
                        return "notes", "card_bronze.notes_raw"

                # If CSV or tabular data
                if blob_name.endswith(".csv") or "." not in os.path.basename(blob_name):
                    header_bytes = blob.download_as_bytes(start=0, end=2048)
                    lines = header_bytes.decode("utf-8", errors="ignore").splitlines()
                    if lines:
                        header_line = lines[0]
                        cols = {c.strip().lower().replace('"', '').replace("'", "") for c in header_line.split(",")}

                        if {"txn_id", "amount"}.issubset(cols) or {"txn_timestamp", "channel"}.issubset(cols):
                            return "card_transactions", "card_bronze.card_transactions"
                        elif {"repayment_id"}.issubset(cols) or ({"paid_at", "amount"}.issubset(cols) and "payer_name" in cols):
                            return "card_repayments", "card_bronze.card_repayments"
                        elif {"dispute_id"}.issubset(cols) or {"dispute_date", "reason"}.issubset(cols):
                            return "disputes", "card_bronze.disputes"
                        elif {"customer_id", "credit_limit"}.issubset(cols) or {"customer_since", "home_city"}.issubset(cols):
                            return "customers", "card_bronze.customers"
                        elif {"merchant_id", "merchant_name"}.issubset(cols) or {"onboarded_date", "merchant_type"}.issubset(cols):
                            return "merchants", "card_bronze.merchants"
                        elif {"event_id", "event_type"}.issubset(cols) or {"event_time", "event_type"}.issubset(cols):
                            return "account_events", "card_bronze.account_events"
            except Exception as e:
                logger.warning(f"Header schema fingerprinting check failed for {blob_name}: {e}")

        return None

    def ensure_bronze_tables(self) -> None:
        """Ensures all target Bronze tables exist before ingestion."""
        # 0. Setup schemas
        self.bq.execute_query("CREATE SCHEMA IF NOT EXISTS `card_bronze`;")
        self.watermark.ensure_control_tables()

        # Customers
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.customers` (
          customer_id STRING, full_name STRING, home_city STRING, occupation STRING,
          monthly_income STRING, credit_limit STRING, customer_since STRING,
          source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)
        # Merchants
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.merchants` (
          merchant_id STRING, merchant_name STRING, category STRING,
          merchant_type STRING, city STRING, onboarded_date STRING,
          source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)
        # Card Transactions
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.card_transactions` (
          txn_id STRING, customer_id STRING, txn_timestamp STRING, amount STRING,
          merchant_id STRING, channel STRING, txn_city STRING, status STRING,
          source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)
        # Card Repayments
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.card_repayments` (
          repayment_id STRING, customer_id STRING, paid_at STRING, amount STRING,
          method STRING, payer_name STRING, source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)
        # Disputes
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.disputes` (
          dispute_id STRING, customer_id STRING, txn_id STRING, dispute_date STRING,
          reason STRING, status STRING, source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)
        # Account Events
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.account_events` (
          event_id STRING, customer_id STRING, event_time STRING, event_type STRING,
          source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)
        # Notes Raw
        self.bq.execute_query("""
        CREATE TABLE IF NOT EXISTS `card_bronze.notes_raw` (
          file_name STRING, raw_text STRING, source_file STRING, batch_id STRING, load_timestamp DATETIME
        );
        """)

    def scan_for_delta_files(self) -> List[Dict[str, Any]]:
        """Scans GCS bucket and returns blobs that have not been ingested."""
        if not self.storage_client:
            self.storage_client = storage.Client()

        bucket = self.storage_client.bucket(self.bucket_name)
        ingested_map = self.watermark.get_ingested_files_map()
        delta_files = []

        logger.info(f"Scanning GCS bucket '{self.bucket_name}' under prefix '{self.raw_prefix}'...")
        blobs = bucket.list_blobs(prefix=self.raw_prefix)

        for blob in blobs:
            if blob.name.endswith("/"):
                continue  # Skip virtual directory markers

            classification = self.classify_blob(blob.name, blob=blob)
            if not classification:
                logger.warning(f"File '{blob.name}' could not be matched by filename pattern or schema header. Skipping.")
                continue

            entity_type, target_table = classification
            file_uri = f"gs://{self.bucket_name}/{blob.name}"

            # Check if file has already been ingested with same generation and ETag
            prior = ingested_map.get(file_uri)
            if prior and prior.get("generation") == blob.generation and prior.get("etag") == blob.etag:
                continue

            delta_files.append({
                "blob": blob,
                "file_uri": file_uri,
                "file_name": os.path.basename(blob.name),
                "entity_type": entity_type,
                "target_table": target_table,
                "generation": blob.generation,
                "etag": blob.etag,
                "size_bytes": blob.size,
                "updated_time": blob.updated.isoformat() if blob.updated else datetime.now(timezone.utc).isoformat(),
            })

        logger.info(f"Discovered {len(delta_files)} delta file(s) ready for ingestion.")
        return delta_files

    def ingest_delta(self, custom_batch_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes delta ingestion from GCS into card_bronze.
        Returns execution summary dict with batch_id, file count, and row metrics.
        """
        self.ensure_bronze_tables()
        delta_files = self.scan_for_delta_files()

        if not delta_files:
            return {
                "status": "SKIPPED",
                "batch_id": None,
                "message": "No new or modified files found in GCS bucket.",
                "files_ingested": 0,
                "rows_ingested": 0,
            }

        batch_id = custom_batch_id or self.generate_batch_id()
        total_rows = 0
        ingested_files_summary = []

        logger.info(f"Starting Bronze Ingestion for Batch: {batch_id} ({len(delta_files)} files)")

        for item in delta_files:
            entity_type = item["entity_type"]
            target_table = item["target_table"]
            file_uri = item["file_uri"]
            file_name = item["file_name"]
            blob = item["blob"]

            try:
                if entity_type == "notes":
                    # Ingest notes text
                    raw_content = blob.download_as_text()
                    insert_query = f"""
                    INSERT INTO `{target_table}` (file_name, raw_text, source_file, batch_id, load_timestamp)
                    VALUES (@file_name, @raw_text, @source_file, @batch_id, DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata'))
                    """
                    params = [
                        bigquery.ScalarQueryParameter("file_name", "STRING", file_name),
                        bigquery.ScalarQueryParameter("raw_text", "STRING", raw_content),
                        bigquery.ScalarQueryParameter("source_file", "STRING", f"notes/{file_name}"),
                        bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id),
                    ]
                    self.bq.execute_query(insert_query, parameters=params)
                    rows_loaded = 1
                else:
                    # Ingest CSV file into temporary staging table with all columns strictly typed as STRING
                    safe_batch = re.sub(r'[^A-Za-z0-9_]', '_', batch_id)
                    safe_entity = re.sub(r'[^A-Za-z0-9_]', '_', entity_type)
                    stage_table = f"card_bronze._stage_{safe_entity}_{safe_batch}"
                    cols = ENTITY_COLUMNS.get(entity_type, [])

                    try:
                        if cols:
                            cols_schema = ", ".join([f"`{c}` STRING" for c in cols])
                            select_casts = ", ".join([f"CAST(`{c}` AS STRING) AS `{c}`" for c in cols])
                            target_cols = ", ".join([f"`{c}`" for c in cols])

                            load_sql = f"""
                            LOAD DATA OVERWRITE `{stage_table}` (
                              {cols_schema}
                            )
                            FROM FILES (
                              format = 'CSV',
                              uris = ['{file_uri}'],
                              skip_leading_rows = 1
                            );
                            """
                            self.bq.execute_query(load_sql)

                            # Append into main bronze table with provenance columns via parameters
                            append_sql = f"""
                            INSERT INTO `{target_table}` (
                              {target_cols}, `source_file`, `batch_id`, `load_timestamp`
                            )
                            SELECT 
                              {select_casts},
                              @source_file AS source_file,
                              @batch_id AS batch_id,
                              DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata') AS load_timestamp
                            FROM `{stage_table}`;
                            """
                            append_params = [
                                bigquery.ScalarQueryParameter("source_file", "STRING", file_name),
                                bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id),
                            ]
                            self.bq.execute_query(append_sql, parameters=append_params)
                        else:
                            # Generic fallback
                            load_sql = f"""
                            LOAD DATA OVERWRITE `{stage_table}`
                            FROM FILES (
                              format = 'CSV',
                              uris = ['{file_uri}'],
                              skip_leading_rows = 1
                            );
                            """
                            self.bq.execute_query(load_sql)

                            append_sql = f"""
                            INSERT INTO `{target_table}`
                            SELECT 
                              t.*,
                              @source_file AS source_file,
                              @batch_id AS batch_id,
                              DATETIME(CURRENT_TIMESTAMP(), 'Asia/Kolkata') AS load_timestamp
                            FROM `{stage_table}` t;
                            """
                            append_params = [
                                bigquery.ScalarQueryParameter("source_file", "STRING", file_name),
                                bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id),
                            ]
                            self.bq.execute_query(append_sql, parameters=append_params)

                        # Get row count
                        count_rows = self.bq.execute_query(f"SELECT COUNT(1) AS cnt FROM `{stage_table}`")
                        rows_loaded = count_rows[0]["cnt"] if count_rows else 0
                    finally:
                        # Cleanup staging table
                        try:
                            self.bq.execute_query(f"DROP TABLE IF EXISTS `{stage_table}`;")
                        except Exception:
                            pass

                # Record in gcs_ingestion_log
                self.watermark.record_file_ingestion(
                    file_uri=file_uri,
                    file_name=file_name,
                    entity_type=entity_type,
                    file_etag=item["etag"],
                    gcs_generation_id=item["generation"],
                    file_size_bytes=item["size_bytes"],
                    gcs_updated_time=item["updated_time"],
                    batch_id=batch_id,
                    status="INGESTED",
                    row_count=rows_loaded,
                )

                # Update watermark table immediately for Bronze stage
                self.watermark.update_pipeline_watermark(
                    entity_name=entity_type,
                    batch_id=batch_id,
                    rows_bronze=rows_loaded,
                    rows_silver=0,
                    rows_rejected=0,
                    discrepancy=0,
                )

                total_rows += rows_loaded
                ingested_files_summary.append({
                    "file_name": file_name,
                    "entity_type": entity_type,
                    "rows": rows_loaded,
                })
                logger.info(f"Ingested {file_name} ({rows_loaded} rows) into {target_table}.")

            except Exception as e:
                logger.error(f"Failed to ingest file {file_uri}: {e}")
                self.watermark.record_file_ingestion(
                    file_uri=file_uri,
                    file_name=file_name,
                    entity_type=entity_type,
                    file_etag=item["etag"],
                    gcs_generation_id=item["generation"],
                    file_size_bytes=item["size_bytes"],
                    gcs_updated_time=item["updated_time"],
                    batch_id=batch_id,
                    status="FAILED",
                    row_count=0,
                    error_message=str(e),
                )
                raise

        return {
            "status": "SUCCESS",
            "batch_id": batch_id,
            "message": f"Successfully ingested {len(delta_files)} delta file(s) ({total_rows} total rows).",
            "files_ingested": len(delta_files),
            "rows_ingested": total_rows,
            "files": ingested_files_summary,
        }
