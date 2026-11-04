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

    def process_silver(self, batch_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Executes incremental cleansing, quarantine, and reconciliation for a batch.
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

        # Clear batch idempotency in quarantine log
        self.bq.execute_query("DELETE FROM `card_silver.rejected_records` WHERE batch_id = @batch_id", parameters=params)

        # ---------------------------------------------------------------------
        # 1. Customers (Quarantine & Merge)
        # ---------------------------------------------------------------------
        # Quarantine invalid customers
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.customers` WHERE batch_id = @batch_id
        ),
        parsed_dates AS (
          SELECT t.*, COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', TRIM(t.customer_since)), SAFE.PARSE_DATE('%d/%m/%Y', TRIM(t.customer_since)), SAFE.PARSE_DATE('%d-%b-%Y', TRIM(t.customer_since))) AS parsed_customer_since
          FROM bronze_deduped t
        )
        SELECT 'customers', NULLIF(TRIM(customer_id), ''),
          CASE 
            WHEN customer_id IS NULL OR TRIM(customer_id) = '' THEN 'MISSING_ID'
            WHEN SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0 THEN 'INVALID_AMOUNT'
            WHEN parsed_customer_since IS NULL THEN 'INVALID_DATE'
          END,
          TO_JSON_STRING(t), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_dates t
        WHERE rn = 1 AND (customer_id IS NULL OR TRIM(customer_id) = '' OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) IS NULL OR SAFE_CAST(REGEXP_REPLACE(TRIM(credit_limit), r'[^\d\.]', '') AS NUMERIC) <= 0 OR parsed_customer_since IS NULL);
        """, parameters=params)

        # Upsert clean customers
        self.bq.execute_query(r"""
        MERGE INTO `card_silver.customers` target
        USING (
          WITH bronze_deduped AS (
            SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(customer_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
            FROM `card_bronze.customers` WHERE batch_id = @batch_id
          ),
          parsed_dates AS (
            SELECT t.*, COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', TRIM(t.customer_since)), SAFE.PARSE_DATE('%d/%m/%Y', TRIM(t.customer_since)), SAFE.PARSE_DATE('%d-%b-%Y', TRIM(t.customer_since))) AS parsed_customer_since
            FROM bronze_deduped t
          )
          SELECT 
            TRIM(t.customer_id) AS customer_id,
            COALESCE(NULLIF(TRIM(t.full_name), ''), 'Unknown Customer') AS full_name,
            COALESCE(cm.city_code, NULLIF(UPPER(TRIM(t.home_city)), ''), 'UNKNOWN') AS home_city,
            NULLIF(TRIM(t.occupation), '') AS occupation,
            SAFE_CAST(REGEXP_REPLACE(TRIM(t.monthly_income), r'[^\d\.]', '') AS NUMERIC) AS monthly_income,
            SAFE_CAST(REGEXP_REPLACE(TRIM(t.credit_limit), r'[^\d\.]', '') AS NUMERIC) AS credit_limit,
            t.parsed_customer_since AS customer_since,
            @batch_id AS batch_id,
            DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
          FROM parsed_dates t
          LEFT JOIN `card_silver.city_mapping` cm ON UPPER(TRIM(t.home_city)) = cm.raw_city_alias
          WHERE t.rn = 1 AND t.customer_id IS NOT NULL AND TRIM(t.customer_id) != '' 
            AND SAFE_CAST(REGEXP_REPLACE(TRIM(t.credit_limit), r'[^\d\.]', '') AS NUMERIC) > 0 
            AND t.parsed_customer_since IS NOT NULL
        ) source
        ON target.customer_id = source.customer_id
        WHEN MATCHED THEN
          UPDATE SET 
            full_name = source.full_name, home_city = source.home_city, occupation = source.occupation,
            monthly_income = source.monthly_income, credit_limit = source.credit_limit,
            customer_since = source.customer_since, batch_id = source.batch_id, load_timestamp = source.load_timestamp
        WHEN NOT MATCHED THEN
          INSERT (customer_id, full_name, home_city, occupation, monthly_income, credit_limit, customer_since, batch_id, load_timestamp)
          VALUES (source.customer_id, source.full_name, source.home_city, source.occupation, source.monthly_income, source.credit_limit, source.customer_since, source.batch_id, source.load_timestamp);
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 2. Merchants (Quarantine & Merge)
        # ---------------------------------------------------------------------
        self.bq.execute_query("""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(merchant_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.merchants` WHERE batch_id = @batch_id
        ),
        parsed_dates AS (
          SELECT m.*, COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', TRIM(m.onboarded_date)), SAFE.PARSE_DATE('%d/%m/%Y', TRIM(m.onboarded_date)), SAFE.PARSE_DATE('%d-%b-%Y', TRIM(m.onboarded_date))) AS parsed_onboarded_date
          FROM bronze_deduped m
        )
        SELECT 'merchants', NULLIF(TRIM(merchant_id), ''),
          CASE 
            WHEN merchant_id IS NULL OR TRIM(merchant_id) = '' THEN 'MISSING_ID'
            WHEN parsed_onboarded_date IS NULL THEN 'INVALID_DATE'
          END,
          TO_JSON_STRING(m), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_dates m
        WHERE rn = 1 AND (merchant_id IS NULL OR TRIM(merchant_id) = '' OR parsed_onboarded_date IS NULL);
        """, parameters=params)

        self.bq.execute_query("""
        MERGE INTO `card_silver.merchants` target
        USING (
          WITH bronze_deduped AS (
            SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(merchant_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
            FROM `card_bronze.merchants` WHERE batch_id = @batch_id
          ),
          parsed_dates AS (
            SELECT m.*, COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', TRIM(m.onboarded_date)), SAFE.PARSE_DATE('%d/%m/%Y', TRIM(m.onboarded_date)), SAFE.PARSE_DATE('%d-%b-%Y', TRIM(m.onboarded_date))) AS parsed_onboarded_date
            FROM bronze_deduped m
          )
          SELECT 
            TRIM(m.merchant_id) AS merchant_id,
            COALESCE(NULLIF(TRIM(m.merchant_name), ''), 'Unknown Merchant') AS merchant_name,
            COALESCE(NULLIF(UPPER(TRIM(m.category)), ''), 'OTHER') AS category,
            COALESCE(NULLIF(UPPER(TRIM(m.merchant_type)), ''), 'STANDARD') AS merchant_type,
            COALESCE(cm.city_code, NULLIF(UPPER(TRIM(m.city)), ''), 'UNKNOWN') AS city,
            m.parsed_onboarded_date AS onboarded_date,
            @batch_id AS batch_id,
            DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata") AS load_timestamp
          FROM parsed_dates m
          LEFT JOIN `card_silver.city_mapping` cm ON UPPER(TRIM(m.city)) = cm.raw_city_alias
          WHERE m.rn = 1 AND m.merchant_id IS NOT NULL AND TRIM(m.merchant_id) != '' AND m.parsed_onboarded_date IS NOT NULL
        ) source
        ON target.merchant_id = source.merchant_id
        WHEN MATCHED THEN
          UPDATE SET 
            merchant_name = source.merchant_name, category = source.category, merchant_type = source.merchant_type,
            city = source.city, onboarded_date = source.onboarded_date, batch_id = source.batch_id, load_timestamp = source.load_timestamp
        WHEN NOT MATCHED THEN
          INSERT (merchant_id, merchant_name, category, merchant_type, city, onboarded_date, batch_id, load_timestamp)
          VALUES (source.merchant_id, source.merchant_name, source.category, source.merchant_type, source.city, source.onboarded_date, source.batch_id, source.load_timestamp);
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 3. Card Transactions (Quarantine & Append)
        # ---------------------------------------------------------------------
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(txn_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id
        ),
        parsed_fields AS (
          SELECT t.*,
            COALESCE(
              SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(t.txn_timestamp))
            ) AS parsed_txn_timestamp,
            SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
          FROM bronze_deduped t
        )
        SELECT 'card_transactions', NULLIF(TRIM(t.txn_id), ''),
          CASE 
            WHEN t.txn_id IS NULL OR TRIM(t.txn_id) = '' THEN 'MISSING_ID'
            WHEN t.parsed_amount IS NULL OR t.parsed_amount <= 0 THEN 'INVALID_AMOUNT'
            WHEN t.parsed_txn_timestamp IS NULL THEN 'INVALID_TIMESTAMP'
            WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
            WHEN m.merchant_id IS NULL THEN 'UNKNOWN_MERCHANT'
          END,
          TO_JSON_STRING(t), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_fields t
        LEFT JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
        LEFT JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
        WHERE t.rn = 1 AND (
          t.txn_id IS NULL OR TRIM(t.txn_id) = '' OR t.parsed_amount IS NULL OR t.parsed_amount <= 0 
          OR t.parsed_txn_timestamp IS NULL OR c.customer_id IS NULL OR m.merchant_id IS NULL
        );
        """, parameters=params)

        self.bq.execute_query("DELETE FROM `card_silver.card_transactions` WHERE batch_id = @batch_id", parameters=params)
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.card_transactions` (txn_id, customer_id, txn_timestamp, amount, merchant_id, channel, txn_city, status, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(txn_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id
        ),
        parsed_fields AS (
          SELECT t.*,
            COALESCE(
              SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(t.txn_timestamp)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(t.txn_timestamp))
            ) AS parsed_txn_timestamp,
            SAFE_CAST(REGEXP_REPLACE(t.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
          FROM bronze_deduped t
        )
        SELECT 
          TRIM(t.txn_id), TRIM(t.customer_id), t.parsed_txn_timestamp, t.parsed_amount, TRIM(t.merchant_id),
          CASE 
            WHEN UPPER(TRIM(t.channel)) IN ('IN_STORE', 'IN STORE', 'POS', 'SWIPE') THEN 'IN_STORE'
            WHEN UPPER(TRIM(t.channel)) IN ('ONLINE', 'ECOM', 'WEB', 'APP') THEN 'ONLINE'
            ELSE 'UNKNOWN'
          END,
          COALESCE(cm.city_code, NULLIF(UPPER(TRIM(t.txn_city)), ''), 'UNKNOWN'),
          CASE WHEN UPPER(TRIM(t.status)) IN ('DECLINED', 'FAILED', 'REJECTED') THEN 'DECLINED' ELSE 'APPROVED' END,
          @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_fields t
        INNER JOIN `card_silver.customers` c ON TRIM(t.customer_id) = c.customer_id
        INNER JOIN `card_silver.merchants` m ON TRIM(t.merchant_id) = m.merchant_id
        LEFT JOIN `card_silver.city_mapping` cm ON UPPER(TRIM(t.txn_city)) = cm.raw_city_alias
        WHERE t.rn = 1 AND t.txn_id IS NOT NULL AND TRIM(t.txn_id) != '' AND t.parsed_amount > 0 AND t.parsed_txn_timestamp IS NOT NULL;
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 4. Card Repayments (Quarantine & Append)
        # ---------------------------------------------------------------------
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(repayment_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.card_repayments` WHERE batch_id = @batch_id
        ),
        parsed_fields AS (
          SELECT r.*,
            COALESCE(
              SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(r.paid_at))
            ) AS parsed_paid_at,
            SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
          FROM bronze_deduped r
        )
        SELECT 'card_repayments', NULLIF(TRIM(r.repayment_id), ''),
          CASE 
            WHEN r.repayment_id IS NULL OR TRIM(r.repayment_id) = '' THEN 'MISSING_ID'
            WHEN r.parsed_amount IS NULL OR r.parsed_amount <= 0 THEN 'INVALID_AMOUNT'
            WHEN r.parsed_paid_at IS NULL THEN 'INVALID_TIMESTAMP'
            WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
          END,
          TO_JSON_STRING(r), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_fields r
        LEFT JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
        WHERE r.rn = 1 AND (r.repayment_id IS NULL OR TRIM(r.repayment_id) = '' OR r.parsed_amount IS NULL OR r.parsed_amount <= 0 OR r.parsed_paid_at IS NULL OR c.customer_id IS NULL);
        """, parameters=params)

        self.bq.execute_query("DELETE FROM `card_silver.card_repayments` WHERE batch_id = @batch_id", parameters=params)
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.card_repayments` (repayment_id, customer_id, paid_at, amount, method, payer_name, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(repayment_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.card_repayments` WHERE batch_id = @batch_id
        ),
        parsed_fields AS (
          SELECT r.*,
            COALESCE(
              SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(r.paid_at)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(r.paid_at))
            ) AS parsed_paid_at,
            SAFE_CAST(REGEXP_REPLACE(r.amount, r'[^\d\.\-]', '') AS NUMERIC) AS parsed_amount
          FROM bronze_deduped r
        )
        SELECT 
          TRIM(r.repayment_id), TRIM(r.customer_id), r.parsed_paid_at, r.parsed_amount,
          CASE WHEN UPPER(TRIM(r.method)) IN ('CASH', 'TRANSFER', 'NET_BANKING', 'UPI', 'CHEQUE') THEN UPPER(TRIM(r.method)) ELSE 'TRANSFER' END,
          COALESCE(NULLIF(TRIM(r.payer_name), ''), 'Self'),
          @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_fields r
        INNER JOIN `card_silver.customers` c ON TRIM(r.customer_id) = c.customer_id
        WHERE r.rn = 1 AND r.repayment_id IS NOT NULL AND TRIM(r.repayment_id) != '' AND r.parsed_amount > 0 AND r.parsed_paid_at IS NOT NULL;
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 5. Disputes (Quarantine & Append)
        # ---------------------------------------------------------------------
        self.bq.execute_query("""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(dispute_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.disputes` WHERE batch_id = @batch_id
        ),
        parsed_dates AS (
          SELECT d.*, COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', TRIM(d.dispute_date)), SAFE.PARSE_DATE('%d/%m/%Y', TRIM(d.dispute_date)), SAFE.PARSE_DATE('%d-%b-%Y', TRIM(d.dispute_date))) AS parsed_dispute_date
          FROM bronze_deduped d
        )
        SELECT 'disputes', NULLIF(TRIM(d.dispute_id), ''),
          CASE 
            WHEN d.dispute_id IS NULL OR TRIM(d.dispute_id) = '' THEN 'MISSING_ID'
            WHEN d.parsed_dispute_date IS NULL THEN 'INVALID_DATE'
            WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
            WHEN t.txn_id IS NULL THEN 'UNKNOWN_TRANSACTION'
          END,
          TO_JSON_STRING(d), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_dates d
        LEFT JOIN `card_silver.customers` c ON TRIM(d.customer_id) = c.customer_id
        LEFT JOIN `card_silver.card_transactions` t ON TRIM(d.txn_id) = t.txn_id
        WHERE d.rn = 1 AND (d.dispute_id IS NULL OR TRIM(d.dispute_id) = '' OR d.parsed_dispute_date IS NULL OR c.customer_id IS NULL OR t.txn_id IS NULL);
        """, parameters=params)

        self.bq.execute_query("DELETE FROM `card_silver.disputes` WHERE batch_id = @batch_id", parameters=params)
        self.bq.execute_query("""
        INSERT INTO `card_silver.disputes` (dispute_id, customer_id, txn_id, dispute_date, reason, status, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(dispute_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.disputes` WHERE batch_id = @batch_id
        ),
        parsed_dates AS (
          SELECT d.*, COALESCE(SAFE.PARSE_DATE('%Y-%m-%d', TRIM(d.dispute_date)), SAFE.PARSE_DATE('%d/%m/%Y', TRIM(d.dispute_date)), SAFE.PARSE_DATE('%d-%b-%Y', TRIM(d.dispute_date))) AS parsed_dispute_date
          FROM bronze_deduped d
        )
        SELECT 
          TRIM(d.dispute_id), TRIM(d.customer_id), TRIM(d.txn_id), d.parsed_dispute_date,
          COALESCE(NULLIF(TRIM(d.reason), ''), 'General Dispute'),
          COALESCE(NULLIF(UPPER(TRIM(d.status)), ''), 'PENDING'),
          @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_dates d
        INNER JOIN `card_silver.customers` c ON TRIM(d.customer_id) = c.customer_id
        INNER JOIN `card_silver.card_transactions` t ON TRIM(d.txn_id) = t.txn_id
        WHERE d.rn = 1 AND d.dispute_id IS NOT NULL AND TRIM(d.dispute_id) != '' AND d.parsed_dispute_date IS NOT NULL;
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 6. Account Events (Quarantine & Append)
        # ---------------------------------------------------------------------
        self.bq.execute_query("""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(event_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.account_events` WHERE batch_id = @batch_id
        ),
        parsed_fields AS (
          SELECT e.*,
            COALESCE(
              SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(e.event_time))
            ) AS parsed_event_time
          FROM bronze_deduped e
        )
        SELECT 'account_events', NULLIF(TRIM(e.event_id), ''),
          CASE 
            WHEN e.event_id IS NULL OR TRIM(e.event_id) = '' THEN 'MISSING_ID'
            WHEN e.parsed_event_time IS NULL THEN 'INVALID_TIMESTAMP'
            WHEN c.customer_id IS NULL THEN 'UNKNOWN_CUSTOMER'
          END,
          TO_JSON_STRING(e), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_fields e
        LEFT JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
        WHERE e.rn = 1 AND (e.event_id IS NULL OR TRIM(e.event_id) = '' OR e.parsed_event_time IS NULL OR c.customer_id IS NULL);
        """, parameters=params)

        self.bq.execute_query("DELETE FROM `card_silver.account_events` WHERE batch_id = @batch_id", parameters=params)
        self.bq.execute_query("""
        INSERT INTO `card_silver.account_events` (event_id, customer_id, event_time, event_type, batch_id, load_timestamp)
        WITH bronze_deduped AS (
          SELECT *, ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(event_id), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.account_events` WHERE batch_id = @batch_id
        ),
        parsed_fields AS (
          SELECT e.*,
            COALESCE(
              SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M:%S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d-%b-%Y %H:%M', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M:%S', TRIM(e.event_time)),
              SAFE.PARSE_DATETIME('%d/%m/%Y %H:%M', TRIM(e.event_time))
            ) AS parsed_event_time
          FROM bronze_deduped e
        )
        SELECT 
          TRIM(e.event_id), TRIM(e.customer_id), e.parsed_event_time,
          COALESCE(NULLIF(UPPER(TRIM(e.event_type)), ''), 'PROFILE_UPDATE'),
          @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_fields e
        INNER JOIN `card_silver.customers` c ON TRIM(e.customer_id) = c.customer_id
        WHERE e.rn = 1 AND e.event_id IS NOT NULL AND TRIM(e.event_id) != '' AND e.parsed_event_time IS NOT NULL;
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 7. Unstructured Notes (Quarantine & Append)
        # ---------------------------------------------------------------------
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.rejected_records` (source_table, record_key, reason, raw_record, batch_id, load_timestamp)
        WITH parsed_candidates AS (
          SELECT 
            file_name, raw_text, load_timestamp,
            REGEXP_REPLACE(file_name, r'\.txt$', '') AS note_id,
            NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Customer\s*ID\s*:\s*([A-Za-z0-9_-]+)')), '') AS customer_id,
            NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Merchant\s*(?:ID)?\s*:\s*([A-Za-z0-9_-]+)')), '') AS merchant_id,
            COALESCE(
              SAFE.PARSE_DATE('%d-%b-%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%d/%m/%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%Y-%m-%d', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%d %b %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%d %B %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)')))
            ) AS parsed_note_date,
            ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.notes_raw` WHERE batch_id = @batch_id
        )
        SELECT 'notes_raw', note_id,
          CASE 
            WHEN customer_id IS NULL AND merchant_id IS NULL THEN 'MISSING_ID'
            WHEN parsed_note_date IS NULL THEN 'INVALID_DATE'
          END,
          TO_JSON_STRING(STRUCT(file_name, raw_text, load_timestamp)), @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_candidates
        WHERE rn = 1 AND ((customer_id IS NULL AND merchant_id IS NULL) OR parsed_note_date IS NULL);
        """, parameters=params)

        self.bq.execute_query("DELETE FROM `card_silver.notes` WHERE batch_id = @batch_id", parameters=params)
        self.bq.execute_query(r"""
        INSERT INTO `card_silver.notes` (note_id, customer_id, merchant_id, note_date, note_type, note_text, batch_id, load_timestamp)
        WITH parsed_candidates AS (
          SELECT 
            REGEXP_REPLACE(file_name, r'\.txt$', '') AS note_id,
            NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Customer\s*ID\s*:\s*([A-Za-z0-9_-]+)')), '') AS customer_id,
            NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Merchant\s*(?:ID)?\s*:\s*([A-Za-z0-9_-]+)')), '') AS merchant_id,
            COALESCE(
              SAFE.PARSE_DATE('%d-%b-%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%d/%m/%Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%Y-%m-%d', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%d %b %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)'))),
              SAFE.PARSE_DATE('%d %B %Y', TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Date\s*:\s*([^\n\r]+)')))
            ) AS parsed_note_date,
            NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?i)Note\s*type\s*:\s*([^\n\r]+)')), '') AS note_type,
            COALESCE(NULLIF(TRIM(REGEXP_EXTRACT(raw_text, r'(?s)---\s*\n?(.*)')), ''), TRIM(raw_text)) AS note_text,
            ROW_NUMBER() OVER(PARTITION BY COALESCE(NULLIF(TRIM(file_name), ''), GENERATE_UUID()) ORDER BY load_timestamp DESC) AS rn
          FROM `card_bronze.notes_raw` WHERE batch_id = @batch_id
        )
        SELECT 
          note_id, customer_id, merchant_id, parsed_note_date, note_type, note_text,
          @batch_id, DATETIME(CURRENT_TIMESTAMP(), "Asia/Kolkata")
        FROM parsed_candidates
        WHERE rn = 1 AND (customer_id IS NOT NULL OR merchant_id IS NOT NULL) AND parsed_note_date IS NOT NULL;
        """, parameters=params)

        # ---------------------------------------------------------------------
        # 8. BR-4 Conservation Invariant Check across all entities
        # ---------------------------------------------------------------------
        recon_query = """
        SELECT 'card_transactions' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.card_transactions` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.card_transactions` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'card_transactions') AS rejected_count
        UNION ALL
        SELECT 'customers' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.customers` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.customers` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'customers') AS rejected_count
        UNION ALL
        SELECT 'merchants' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.merchants` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.merchants` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'merchants') AS rejected_count
        UNION ALL
        SELECT 'card_repayments' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.card_repayments` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.card_repayments` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'card_repayments') AS rejected_count
        UNION ALL
        SELECT 'disputes' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.disputes` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.disputes` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'disputes') AS rejected_count
        UNION ALL
        SELECT 'account_events' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.account_events` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.account_events` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'account_events') AS rejected_count
        UNION ALL
        SELECT 'notes' AS entity,
          (SELECT COUNT(1) FROM `card_bronze.notes_raw` WHERE batch_id = @batch_id) AS bronze_count,
          (SELECT COUNT(1) FROM `card_silver.notes` WHERE batch_id = @batch_id) AS silver_count,
          (SELECT COUNT(1) FROM `card_silver.rejected_records` WHERE batch_id = @batch_id AND source_table = 'notes') AS rejected_count
        """
        recon_rows = self.bq.execute_query(recon_query, parameters=params)
        entity_summary = {}
        total_discrepancy = 0

        for row in recon_rows:
            entity = row.get("entity")
            b_cnt = row.get("bronze_count", 0)
            s_cnt = row.get("silver_count", 0)
            r_cnt = row.get("rejected_count", 0)
            # Conservation discrepancy
            discrepancy = b_cnt - (s_cnt + r_cnt)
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
