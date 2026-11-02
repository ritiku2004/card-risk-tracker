# Card Risk Tracker & AI Investigation Agent

Production-grade Medallion data engineering pipeline and autonomous credit card risk investigation platform built on **Google Cloud BigQuery** and the official **Google Agent Development Kit (`google-adk`)** powered by **Gemini 2.5 Flash**.

---

## 🏗️ System Architecture

The platform operates across two foundational pillars:
1. **Medallion Data Pipeline (Week 1):** Ingests raw data from Cloud Storage into `card_bronze`, cleans and quarantines invalid records in `card_silver`, and generates analytical marts and exactly **12 benchmark risk alerts** in `card_gold`.
2. **AI Card Risk Investigation Agent (Weeks 2 & 3):** An autonomous cognitive agent built with **Google ADK (`google-adk`)** and Gemini 2.5 Flash that investigates each alert, queries 8 read-only BigQuery tools across 4 leads (A–D), reads unstructured support notes as data, and outputs an auditable case dossier.

```
+---------------------+     +-----------------------+     +------------------------+
|     card_bronze     | --> |      card_silver      | --> |       card_gold        |
| Raw Ingestion (GCS) |     | Deduplicated, Cleaned |     | Aggregations, Marts    |
| Untouched backups   |     | Type-Cast, Normalized |     | Rules & 12 Risk Alerts |
+---------------------+     +-----------------------+     +-----------+------------+
                                        |                             |
                                        v                             v (12 Alerts)
                            +-----------------------+     +------------------------+
                            |     card_silver.      |     |  Google ADK AI Agent   |
                            |   rejected_records    |     |  (Gemini 2.5 Flash)    |
                            +-----------------------+     +-----------+------------+
                                                                      |
                                                                      v
                                                          +------------------------+
                                                          |  card_gold.agent_runs  |
                                                          |  & Analyst Workbench   |
                                                          +------------------------+
```

---

## 🔍 Fraud & AML Alert Rules (BR-6)

Alerts are evaluated on September 2026 card activity against July–August 2026 baselines (62 days). Each customer receives at most 1 alert per rule on the earliest day it triggers:

| Rule | Name | Logic | Config Parameter (`config/rule_config.csv`) | Target Alerts |
| :--- | :--- | :--- | :--- | :---: |
| **R1** | **Spend Spike** | Day's approved spend $\ge$ ₹1,50,000 AND $\ge 3\times$ baseline average daily spend | `min_day_spend: 50000`<br>`spend_multiple: 3` | **3** |
| **R2** | **Two Cities Velocity** | 2 approved in-store swipes in different cities within 180 minutes | `max_gap_minutes: 180` | **3** |
| **R3** | **Repeat Disputes** | $\ge 2$ disputes by the same customer within 30 days | `min_disputes: 2`<br>`window_days: 30` | **3** |
| **R4** | **Card Overpayment** | Running repayments reach prior month's spend + ₹1,00,000 | `excess_amount: 100000` | **3** |
| **Total**| | Evaluated and deduplicated into `card_gold.alerts` | | **Exactly 12** |

---

## 🤖 AI Risk Investigation Agent (Weeks 2–3)

Built strictly according to [`Doc/Card_Risk_Requirement_Doc_2.pdf`](Doc/Card_Risk_Requirement_Doc_2.pdf) using the official `google-adk` framework:

### 1. The Three Recommendation Outcomes
* **`ESCALATE`:** Any red flag found $\rightarrow$ Analyst blocks card, rejects dispute, or files SAR.
* **`CLEAR`:** No red flag, and verified legitimate reason found in records $\rightarrow$ Closes alert.
* **`VERIFY`:** No red flag, but nothing explains the anomaly $\rightarrow$ Analyst contacts customer using agent-drafted questions.

### 2. The 8 Read-Only BigQuery Tools
* `get_alert(alert_id)`: **Step 1 Tool** — alert breach details and triggering IDs.
* `get_customer(customer_id)`: **Basics** — demographic profile, credit limit, 62-day baseline spend, past disputes.
* `get_transactions(customer_id, from, to)`: **Basics** — payments, channels (`IN_STORE`/`ONLINE`), statuses.
* `get_merchant(merchant_id, customer_id)`: **Lead A** — merchant risk profile + customer visit history.
* `get_account_events(customer_id, from, to)`: **Lead B** — mobile/address changes, lost card reports.
* `get_common_point(customer_id, before_date)`: **Lead C** — prior 30-day shops cross-checked with `merchant_fraud_links`.
* `get_repayments(customer_id, from, to)`: **Lead D** — payment methods (`CASH`/`TRANSFER`), payers, `monthly_card_summary`.
* `get_notes(customer_id, merchant_id)`: **Context** — call logs, travel notices, reviews (parsed strictly as **data**).

### 3. Non-Negotiable Invariants & Guardrails
1. **Safety Invariant:** Problem cases are **NEVER** marked `CLEAR`. If `red_flags` exist, recommendation must be `ESCALATE`.
2. **Zero-Hallucination Rate:** 100% of claimed records in `evidence[].record_id` must physically exist in BigQuery (verified by `CitationVerifier`).
3. **Deterministic 3-Run Consistency:** Running all 12 alerts **3 times each** must yield the **identical recommendation outcome** across all 3 iterations.
4. **Audit Trail Persistence:** Every run, timestamp, tool call with inputs/outputs, and final JSON is saved to `card_gold.agent_runs`.

---

## 📂 Project Directory Structure

```text
card-risk-tracker-main/
│
├── config/
│   ├── agent_config.yaml               # Google ADK runtime, model (Gemini 2.5 Flash), temperature: 0.0
│   ├── project_config.yaml             # BigQuery datasets, GCS bucket, IST timezone (+05:30)
│   └── rule_config.csv                 # Decoupled risk thresholds for R1-R4
│
├── Doc/
│   ├── Card_Risk_Requirement_Doc.pdf   # Week 1 Data Engineering specifications
│   ├── Card_Risk_Requirement_Doc_2.pdf # Weeks 2-3 AI Investigation Agent specifications
│   └── notes/                          # Unstructured customer/merchant call logs
│
├── scripts/
│   ├── run_all.sh                      # Runs end-to-end pipeline (Bronze -> Silver -> Gold)
│   ├── run_bronze.sh                   # Ingestion from GCS to card_bronze
│   ├── run_silver.sh                   # Normalization, deduplication, quarantine to card_silver
│   └── run_gold.sh                     # Marts, DQ reconciliation, and 12 alerts in card_gold
│
├── sql/                                # BigQuery DDL, transformations, and marts
│   ├── bronze/                         # Raw ingestion SQL and notes loader
│   ├── silver/                         # City dimensions, entity cleaning, notes parser
│   ├── dq/                             # card_silver.rejected_records quarantine DDL
│   └── gold/                           # Marts (01-03), rules (05-08), 12 alerts (09), DQ report (10)
│
├── src/
│   ├── warehouse/                      # Parameterized BigQuery client wrapper
│   │   └── bq_client.py
│   └── agents/                         # Modular Google ADK AI Agent Subsystem
│       ├── investigator/               # ADKRiskInvestigationAgent (google.adk.Agent & Runner)
│       ├── tools/                      # The 8 read-only BigQuery MCP tools
│       ├── prompts/                    # system.py & discrete playbooks.py (R1-R4)
│       ├── schemas/                    # Pydantic models: dossier.py and evidence.py
│       ├── orchestration/              # runner.py: 3x batch runner & card_gold.agent_runs sink
│       └── validation/                 # citation_guard.py & scorecard.py
│
├── requirements.txt                    # Project dependencies (google-adk, google-genai, etc.)
└── README.md
```

---

## 🚀 Step-by-Step Execution Guide

### 1. Environment Setup

Clone repository and install dependencies:
```bash
# 1. Create and activate virtual environment
python -m venv venv

# On Linux/macOS:
source venv/bin/activate
# On Windows:
.\venv\Scripts\Activate.ps1

# 2. Install production dependencies
pip install -r requirements.txt

# 3. Ensure Google Cloud Authentication is set
gcloud auth application-default login
```

### 2. Run Data Engineering Pipeline (Week 1)

Execute the end-to-end BigQuery pipeline:
```bash
bash scripts/run_all.sh
```
Or run individual layers in order:
```bash
# Step 1: Ingest raw CSVs and notes into card_bronze
bash scripts/run_bronze.sh

# Step 2: Cleanse, normalize city codes, parse notes, and quarantine invalid rows
bash scripts/run_silver.sh

# Step 3: Seed rule_config, build marts, generate 12 alerts, and build DQ report
bash scripts/run_gold.sh
```

#### Verify Data Quality & Alerts
In the BigQuery console or via CLI, check that:
* `card_gold.dq_report`: `conservation_status = 'BALANCED'` and `discrepancy_count = 0` across all 7 entities.
* `card_gold.alerts`: Returns exactly 12 alerts (3 per rule):
  ```sql
  SELECT rule_id, COUNT(*) AS alert_count 
  FROM `card_gold.alerts` 
  GROUP BY rule_id;
  ```

---

### 3. Run AI Investigation Agent (Weeks 2–3)

#### Option A: Run Batch Investigations Across All 12 Alerts (with 3x Consistency Check)
Executes all 12 alerts through the official Google ADK Runner, verifies citations against BigQuery, and appends audit logs to `card_gold.agent_runs`:
```bash
python -m src.agents.orchestration.runner
```

#### Option B: Investigate a Specific Alert Interactively
```python
from src.agents import ADKRiskInvestigationAgent

# Initialize the official Google ADK Agent
agent = ADKRiskInvestigationAgent()

# Investigate a single alert (e.g. Spend Spike or Two Cities Velocity)
dossier, tool_calls = agent.investigate(alert_id="ALT-202609-001")

print("=== INVESTIGATION DOSSIER ===")
print("Alert ID:", dossier.alert_id)
print("Recommendation:", dossier.recommendation)
print("Confidence:", dossier.confidence, f"({dossier.confidence_reason})")
print("Summary:", dossier.summary)
print("Red Flags:", dossier.red_flags)
print("Leads Followed:", dossier.leads_followed)
print("Evidence Records Cited:", len(dossier.evidence))

for item in dossier.evidence:
    print(f" - [{item.source}] ID: {item.record_id} -> {item.fact}")
```

---

## ⚙️ Modifying Rule Thresholds Live (Demo Walkthrough)

To demonstrate decoupled risk configuration without modifying SQL:
1. Edit thresholds in [`config/rule_config.csv`](config/rule_config.csv) (e.g., change `min_day_spend` for R1 from `50000` to `75000`).
2. Re-run `bash scripts/run_gold.sh`.
3. New thresholds are synced directly to `card_gold.rule_config`, candidate views re-evaluate, and new alerts are published immediately.
