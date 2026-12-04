#!/usr/bin/env bash
set -e

# =====================================================================
# run_silver.sh
# Executes Silver Layer Reference Tables, Transformations & Quarantines (BR-4)
# Propagates @batch_id and IST load_timestamp
# =====================================================================
export TZ="Asia/Kolkata"

echo "======================================================"
echo "Starting Silver Layer Processing"
echo "======================================================"

echo "0. Initializing Silver datasets, city references, and table definitions..."
bq query --use_legacy_sql=false < sql/setup/00_create_datasets.sql
bq query --use_legacy_sql=false < sql/setup/01_create_watermark_tables.sql
bq query --use_legacy_sql=false < sql/setup/02_create_bronze_tables.sql
bq query --use_legacy_sql=false < sql/silver/00_city_reference_tables.sql
bq query --use_legacy_sql=false < sql/setup/04_create_silver_tables.sql

# Now resolve BATCH_ID after all upstream control tables exist
if [ -z "$BATCH_ID" ]; then
  BATCH_ID=$(bq query --use_legacy_sql=false --format=csv --max_rows=1 \
    'SELECT batch_id FROM `card_bronze.gcs_ingestion_log` WHERE status="INGESTED" AND batch_id IS NOT NULL ORDER BY ingested_at DESC LIMIT 1' \
    | tail -n 1)
fi

SILVER_START_IST=$(date +"%Y-%m-%d %H:%M:%S IST")

echo "Batch ID       : ${BATCH_ID}"
echo "======================================================"

echo "1. Building card_silver.customers..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/01_silver_customers.sql

echo "2. Building card_silver.merchants..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/02_silver_merchants.sql

echo "3. Building card_silver.card_transactions..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/03_silver_card_transactions.sql

echo "4. Building card_silver.card_repayments..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/04_silver_card_repayments.sql

echo "5. Building card_silver.disputes..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/05_silver_disputes.sql

echo "6. Building card_silver.account_events..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/06_silver_account_events.sql

echo "7. Building card_silver.notes (Unstructured Notes Parsing)..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/07_notes_parse.sql

echo "8. Building card_silver.cards..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/08_silver_cards.sql

echo "9. Building card_silver.customer_contact..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/silver/09_silver_customer_contact.sql

SILVER_END_IST=$(date +"%Y-%m-%d %H:%M:%S IST")
echo "=== Silver Layer completed successfully for Batch: ${BATCH_ID} at ${SILVER_END_IST} ==="
