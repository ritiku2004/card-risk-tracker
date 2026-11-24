#!/usr/bin/env bash
# ==============================================================================
# run_gold.sh
# End-to-End Gold Dataset Builder (BR-5 Summaries + BR-6 Rules & Alerts + DQ Marts)
# Propagates @batch_id and IST load_timestamp
# ==============================================================================
set -e

export TZ="Asia/Kolkata"

GOLD_START_IST=$(date +"%Y-%m-%d %H:%M:%S IST")

# Formatting colors
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

echo -e "${BLUE}=====================================================${NC}"
echo -e "${BLUE}        Building Gold Dataset (card_gold)            ${NC}"
echo -e "${BLUE}        Batch ID: ${BATCH_ID} (${GOLD_START_IST})    ${NC}"
echo -e "${BLUE}=====================================================${NC}"

PROJECT_ID=$(gcloud config get-value project 2>/dev/null || echo "default-project")
echo -e "${CYAN}Target GCP Project:${NC} ${PROJECT_ID}"
echo ""

# 0. Ensure canonical Gold setup exists
echo -e "${YELLOW}[Step 0] Initializing Gold dataset and table definitions...${NC}"
bq query --use_legacy_sql=false < sql/setup/00_create_datasets.sql
bq query --use_legacy_sql=false < sql/setup/02_create_bronze_tables.sql
bq query --use_legacy_sql=false < sql/silver/00_city_reference_tables.sql
bq query --use_legacy_sql=false < sql/setup/04_create_silver_tables.sql
bq query --use_legacy_sql=false < sql/setup/03_create_gold_tables.sql

# Resolve latest Silver batch after Silver tables exist
if [ -z "$BATCH_ID" ]; then
  BATCH_ID=$(bq query --use_legacy_sql=false --format=csv --max_rows=1 \
    'SELECT batch_id FROM `card_silver.card_transactions` WHERE batch_id IS NOT NULL ORDER BY load_timestamp DESC LIMIT 1' \
    | tail -n 1)
fi

# 1. BR-5 Customer Profile (July-August baseline)
echo -e "${YELLOW}[Step 1/8] Building card_gold.customer_profile (BR-5)...${NC}"
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/gold/01_customer_profile.sql

# 2. BR-5 Monthly Card Summary
echo -e "${YELLOW}[Step 2/8] Building card_gold.monthly_card_summary (BR-5)...${NC}"
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/gold/02_monthly_card_summary.sql

# 3. BR-5 Merchant Fraud Links
echo -e "${YELLOW}[Step 3/8] Building card_gold.merchant_fraud_links (BR-5)...${NC}"
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/gold/03_merchant_fraud_links.sql

# 4. BR-6 Rule Configuration (Sync from config/rule_config.csv or seed table)
echo -e "${YELLOW}[Step 4/8] Seeding/Syncing card_gold.rule_config (BR-6)...${NC}"
# Check if config/rule_config.csv exists and has non-zero size
if [ -s "config/rule_config.csv" ]; then
  python sql/gold/load_rule_config.py --csv_path "config/rule_config.csv" --batch_id "${BATCH_ID}"
else
  # If file is empty or missing, seed table via SQL and re-populate the CSV file
  bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/gold/04_seed_rule_config.sql
  mkdir -p config
  cat << 'EOF' > config/rule_config.csv
rule_id,parameter,value,description
R1,min_day_spend,50000,Minimum single-day approved spend in INR to trigger spend spike evaluation
R1,spend_multiple,3,Multiple of July-August baseline average daily spend required to trigger R1
R2,max_gap_minutes,180,Maximum time window in minutes between in-store card transactions in different cities
R3,min_disputes,2,Minimum number of disputes by the same customer within the rolling dispute window
R3,window_days,30,Dispute rolling window size in days
R4,excess_amount,100000,Threshold in INR above August total spend that triggers overpayment AML alert
EOF
fi

# 5. BR-6 Rule Views (R1 to R4)
echo -e "${YELLOW}[Step 5/8] Compiling candidate detection views (R1 - R4)...${NC}"
bq query --use_legacy_sql=false < sql/gold/05_rule_r1_spend_spike.sql
bq query --use_legacy_sql=false < sql/gold/06_rule_r2_two_cities.sql
bq query --use_legacy_sql=false < sql/gold/07_rule_r3_repeat_disputes.sql
bq query --use_legacy_sql=false < sql/gold/08_rule_r4_overpayment.sql

# 6. BR-6 Generate Alerts Table
echo -e "${YELLOW}[Step 6/8] Generating card_gold.alerts (ALT-202609-001..012)...${NC}"
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/gold/09_generate_alerts.sql

# 7. BR-4 Generate Scalable Data Quality Report Table
echo -e "${YELLOW}[Step 7/8] Generating card_gold.dq_report (Batch Reconciliation)...${NC}"
bq query --use_legacy_sql=false --parameter="batch_id:STRING:${BATCH_ID}" < sql/gold/10_dq_report.sql

# 8. Operational Views for Latest Batch & Trends
echo -e "${YELLOW}[Step 8/8] Creating DQ operational views (v_dq_latest_batch, v_dq_batch_trends)...${NC}"
bq query --use_legacy_sql=false < sql/gold/11_dq_views.sql

GOLD_END_IST=$(date +"%Y-%m-%d %H:%M:%S IST")
echo ""
echo -e "${GREEN}✓ All Gold layer tables and views created successfully for Batch: ${BATCH_ID} at ${GOLD_END_IST}!${NC}"
echo ""

# ==============================================================================
# Verification & Row Counts
# ==============================================================================
echo -e "${BLUE}=====================================================${NC}"
echo -e "${BLUE}        Latest Batch Data Quality Scorecard          ${NC}"
echo -e "${BLUE}=====================================================${NC}"

bq query --use_legacy_sql=false '
SELECT 
  batch_id,
  entity_name,
  rows_bronze,
  rows_silver,
  duplicates_removed,
  rows_rejected,
  discrepancy_count,
  conservation_status,
  acceptance_rate_pct,
  rejection_rate_pct,
  primary_rejection_reason,
  rows_used_in_gold,
  gold_alerts_triggered
FROM card_gold.v_dq_latest_batch;
'

echo ""
echo -e "${BLUE}=====================================================${NC}"
echo -e "${BLUE}               Gold Table Row Counts                 ${NC}"
echo -e "${BLUE}=====================================================${NC}"

bq query --use_legacy_sql=false '
SELECT "customer_profile" AS table_name, count(*) AS row_count FROM card_gold.customer_profile
UNION ALL
SELECT "monthly_card_summary", count(*) FROM card_gold.monthly_card_summary
UNION ALL
SELECT "merchant_fraud_links", count(*) FROM card_gold.merchant_fraud_links
UNION ALL
SELECT "rule_config", count(*) FROM card_gold.rule_config
UNION ALL
SELECT "alerts", count(*) FROM card_gold.alerts
UNION ALL
SELECT "dq_report", count(*) FROM card_gold.dq_report;
'

echo ""
echo -e "${BLUE}=====================================================${NC}"
echo -e "${BLUE}          Alerts Reconciliation (3 per rule)         ${NC}"
echo -e "${BLUE}=====================================================${NC}"

bq query --use_legacy_sql=false < sql/gold/check_alerts.sql
