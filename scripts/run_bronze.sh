#!/usr/bin/env bash
set -e

# =====================================================================
# Generate Compact Batch/Load ID and Timestamp in IST (Asia/Kolkata, UTC+5:30)
# Format: B_<YYMMDD>_<HHMM> (e.g., B_261028_1603)
# =====================================================================
export TZ="Asia/Kolkata"

# Inherit BATCH_ID from parent run_all.sh, or generate a unified IST token if run independently
if [ -z "$BATCH_ID" ]; then
  BATCH_ID="B_$(date +'%y%m%d_%H%M')"
fi

LOAD_TIME_IST=$(date +"%Y-%m-%d %H:%M:%S IST")

echo "======================================================"
echo "Starting Bronze Ingestion Run"
echo "Batch ID       : ${BATCH_ID}"
echo "Load Timestamp : ${LOAD_TIME_IST}"
echo "======================================================"

echo "=== Initializing Datasets ==="
bq query --use_legacy_sql=false < sql/setup/00_create_datasets.sql
bq query --use_legacy_sql=false < sql/setup/01_create_watermark_tables.sql
bq query --use_legacy_sql=false < sql/setup/02_create_bronze_tables.sql

echo "=== Loading Bronze Tables with Batch ID: ${BATCH_ID} ==="

echo "1. Loading customers..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/01_load_customers.sql

echo "2. Loading merchants..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/02_load_merchants.sql

echo "3. Loading card_transactions..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/03_load_card_transactions.sql

echo "4. Loading card_repayments..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/04_load_card_repayments.sql

echo "5. Loading disputes..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/05_load_disputes.sql

echo "6. Loading account_events..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/06_load_account_events.sql

echo "7. Loading notes_raw (Python GCS Ingestion)..."
python sql/bronze/07_load_notes_raw.py --batch_id "${BATCH_ID}"

echo "8. Loading cards..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/08_load_cards.sql

echo "9. Loading customer_contact..."
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/bronze/09_load_customer_contact.sql

echo "=== Bronze Layer ingestion completed successfully for Batch: ${BATCH_ID} (${LOAD_TIME_IST}) ==="
