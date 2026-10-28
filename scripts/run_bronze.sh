#!/usr/bin/env bash
set -e

BATCH_ID="B_$(date +'%y%m%d_%H%M')"

echo "=== Loading Bronze Tables ==="

bq query --use_legacy_sql=false --parameter=batch_id:STRING:$BATCH_ID < sql/bronze/01_load_customers.sql

bq query --use_legacy_sql=false --parameter=batch_id:STRING:$BATCH_ID < sql/bronze/02_load_merchants.sql

bq query --use_legacy_sql=false --parameter=batch_id:STRING:$BATCH_ID < sql/bronze/03_load_card_transactions.sql

bq query --use_legacy_sql=false --parameter=batch_id:STRING:$BATCH_ID < sql/bronze/04_load_card_repayments.sql

bq query --use_legacy_sql=false --parameter=batch_id:STRING:$BATCH_ID < sql/bronze/05_load_disputes.sql

bq query --use_legacy_sql=false --parameter=batch_id:STRING:$BATCH_ID < sql/bronze/06_load_account_events.sql

python3 sql/bronze/07_load_notes_raw.py