#!/usr/bin/env bash
set -e

echo "=== Initializing Datasets ==="
# bq query --use_legacy_sql=false < sql/setup/00_create_datasets.sql

echo "=== Loading Bronze Tables ==="
bq query --use_legacy_sql=false < sql/bronze/01_load_customers.sql
bq query --use_legacy_sql=false < sql/bronze/02_load_merchants.sql
bq query --use_legacy_sql=false < sql/bronze/03_load_card_transactions.sql
bq query --use_legacy_sql=false < sql/bronze/04_load_card_repayments.sql
bq query --use_legacy_sql=false < sql/bronze/05_load_disputes.sql
bq query --use_legacy_sql=false < sql/bronze/06_load_account_events.sql
# bq query --use_legacy_sql=false < sql/bronze/07_load_notes_raw.sql

echo "=== Validating Bronze Layer ==="
bq query --use_legacy_sql=false < validation/bronze_validation.sql

echo "Bronze Layer complete!"