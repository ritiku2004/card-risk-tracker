# Card Risk Tracker

Production-grade Medallion data pipeline and credit card risk analytics platform on **Google Cloud BigQuery**.

---

## Architecture

The pipeline processes credit card data through a 3-tier **Medallion Architecture**:

```
+---------------------+     +-----------------------+     +------------------------+
|     card_bronze     | --> |      card_silver      | --> |       card_gold        |
| Raw Ingestion (GCS) |     | Deduplicated, Cleaned |     | Aggregations, Marts    |
| Untouched backups   |     | Type-Cast, Normalized |     | Rules & Risk Alerts    |
+---------------------+     +-----------------------+     +------------------------+
                                        |
                                        v
                            +-----------------------+
                            |     card_silver.      |
                            |   rejected_records    |
                            +-----------------------+
```

- **`card_bronze`**: Ingests raw CSVs and unstructured support notes from Cloud Storage with unified `batch_id` and `load_timestamp` in IST (`Asia/Kolkata`).
- **`card_silver`**: Deduplicates records on primary keys, standardizes cities via relational dimension tables (`city_code`, `city_mapping`), parses notes via regex, and quarantines invalid records into `rejected_records`.
- **`card_gold`**: Produces analytical marts (`customer_profile`, `monthly_card_summary`, `merchant_fraud_links`), manages external thresholds (`rule_config`), generates fraud alerts, and verifies row conservation in `dq_report`.

---

## Fraud & AML Alert Rules (BR-6)

Alerts are evaluated on September 2026 card activity. Each customer receives at most 1 alert per rule on the earliest day it triggers:

| Rule | Name | Logic | Config Parameter (`config/rule_config.csv`) | Expected Alerts |
| :--- | :--- | :--- | :--- | :---: |
| **R1** | **Spend Spike** | Day's approved spend $\ge$ ₹50,000 AND $\ge 3\times$ baseline average daily spend | `min_day_spend: 50000`<br>`spend_multiple: 3` | **3** |
| **R2** | **Two Cities Velocity** | 2 approved in-store swipes in different cities within 180 minutes | `max_gap_minutes: 180` | **3** |
| **R3** | **Repeat Disputes** | $\ge 2$ disputes by the same customer within 30 days | `min_disputes: 2`<br>`window_days: 30` | **3** |
| **R4** | **Card Overpayment** | Running repayments reach prior month's spend + ₹1,00,000 | `excess_amount: 100000` | **3** |
| **Total**| | | | **Exactly 12** |

---

## Data Quality Conservation Invariant (BR-4)

The pipeline enforces zero data leakage across all 7 entities:

$$\text{rows\_bronze} = \text{rows\_silver} + \text{duplicates\_removed} + \text{rows\_rejected}$$

Verified in `card_gold.dq_report` (`conservation_status = 'BALANCED'`, `discrepancy_count = 0`).

---

## Quick Start

### 1. Setup Environment
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 2. Run Pipeline
To run the complete end-to-end pipeline:
```bash
bash scripts/run_all.sh
```

Or run individual layers:
```bash
# 1. Raw Ingestion
bash scripts/run_bronze.sh

# 2. Cleansing, Normalization & Rejections
bash scripts/run_silver.sh

# 3. Analytics Marts, Rules & Alerts
bash scripts/run_gold.sh
```

---

## Modifying Rule Thresholds (Demo)

Rule thresholds are decoupled from SQL:
1. Update parameters in [`config/rule_config.csv`](config/rule_config.csv).
2. Re-run `bash scripts/run_gold.sh`.
3. New thresholds are synced directly into `card_gold.rule_config` and alerts recalculate automatically.
