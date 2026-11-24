#!/usr/bin/env bash
set -e

# ==============================================================================
# run_all.sh
# End-to-End Orchestrator for Card Risk Tracker
# Unifies BATCH_ID and IST timezone across Bronze, Silver, and Gold pipelines
# ==============================================================================
export TZ="Asia/Kolkata"
export BATCH_ID="B_$(date +'%y%m%d_%H%M')"
RUN_START_IST=$(date +"%Y-%m-%d %H:%M:%S IST")

echo "=========================================================="
echo " Starting End-to-End Card Risk Pipeline (Rebuild All)     "
echo " Unified Batch ID : ${BATCH_ID}                           "
echo " Started At (IST) : ${RUN_START_IST}                      "
echo "=========================================================="

# 1. Setup Datasets
echo "--> Initializing BigQuery Datasets and Canonical Tables..."
bq query --use_legacy_sql=false < sql/setup/00_create_datasets.sql
bq query --use_legacy_sql=false < sql/setup/01_create_watermark_tables.sql
bq query --use_legacy_sql=false < sql/setup/02_create_bronze_tables.sql
bq query --use_legacy_sql=false < sql/silver/00_city_reference_tables.sql
bq query --use_legacy_sql=false < sql/setup/04_create_silver_tables.sql
bq query --use_legacy_sql=false < sql/setup/03_create_gold_tables.sql

# 2. Run Bronze Layer
echo "--> Running Bronze Layer Ingestion..."
bash scripts/run_bronze.sh

# 3. Run Silver Layer
echo "--> Running Silver Layer Cleaning & Rejections..."
bash scripts/run_silver.sh

# 4. Run Gold Layer & Rules
echo "--> Running Gold Layer Summaries & Alert Rules..."
bash scripts/run_gold.sh

RUN_END_IST=$(date +"%Y-%m-%d %H:%M:%S IST")
echo "=========================================================="
echo " Pipeline Finished Successfully for Batch: ${BATCH_ID}    "
echo " Finished At (IST): ${RUN_END_IST}                        "
echo "=========================================================="
