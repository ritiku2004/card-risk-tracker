#!/usr/bin/env bash
set -e

# =====================================================================
# run_silver.sh
# Executes Silver Layer Reference Tables, Transformations & Quarantines (BR-4)
# Propagates @batch_id and IST load_timestamp
# =====================================================================
export TZ="Asia/Kolkata"

# Inherit BATCH_ID from parent run_all.sh, or generate a unified IST token if run independently
if [ -z "$BATCH_ID" ]; then
  BATCH_ID="B_$(date +'%y%m%d_%H%M')"
fi

SILVER_START_IST=$(date +"%Y-%m-%d %H:%M:%S IST")

echo "======================================================"
echo "Starting Silver Layer Processing (${SILVER_START_IST})"
echo "Batch ID       : ${BATCH_ID}"
echo "======================================================"

echo "0. Initializing City Reference & Mapping Tables..."
bq query --use_legacy_sql=false < sql/silver/00_city_reference_tables.sql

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

SILVER_END_IST=$(date +"%Y-%m-%d %H:%M:%S IST")
echo "=== Silver Layer completed successfully for Batch: ${BATCH_ID} at ${SILVER_END_IST} ==="
