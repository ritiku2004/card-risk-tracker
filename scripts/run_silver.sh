#!/usr/bin/env bash
set -e

echo "=== Building Silver Tables ==="
echo "Building card_silver.customers..."
bq query --use_legacy_sql=false < sql/silver/01_silver_customers.sql

echo "Building card_silver.merchants..."
bq query --use_legacy_sql=false < sql/silver/02_silver_merchants.sql

echo "Building card_silver.card_transactions..."
bq query --use_legacy_sql=false < sql/silver/03_silver_card_transactions.sql

echo "Building card_silver.card_repayments..."
bq query --use_legacy_sql=false < sql/silver/04_silver_card_repayments.sql

echo "Building card_silver.disputes..."
bq query --use_legacy_sql=false < sql/silver/05_silver_disputes.sql

echo "Building card_silver.account_events..."
bq query --use_legacy_sql=false < sql/silver/06_silver_account_events.sql

# echo "=== Validating Silver Layer & Invariant Audit ==="
# bq query --use_legacy_sql=false < validation/silver_validation.sql

echo "Silver Layer complete!"