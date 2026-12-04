# Card Risk Tracker & Autonomous AI Investigation Agent

Enterprise-grade credit card risk analytics and autonomous AI investigation platform. It marries a high-throughput **Medallion Data Lakehouse on Google Cloud BigQuery** with a deterministic **AI Investigation Agent** built on **Google Agent Development Kit (`google-adk`)** and **Gemini 2.5 Flash**, accompanied by an interactive **FastAPI Human-in-the-Loop (HITL) Analyst Workbench**.

---

## 1. Project Idea & Core Value Proposition

Financial institutions face tens of thousands of credit card fraud and AML alerts daily. Traditional rule-based engines flag anomalies but leave human analysts with the laborious task of manually querying disparate tables, cross-referencing account security changes, verifying merchant reputations, and reading unstructured customer support logs.

**Card Risk Tracker** solves this end-to-end:
1. **Medallion Lakehouse Pipeline:** Ingests raw card transactions, repayments, disputes, customer demographics, and support notes from Cloud Storage (`card_bronze`), validates, type-casts, deduplicates, and quarantines bad records (`card_silver`), and computes rolling baseline risk marts and exactly 12 benchmark fraud/AML alerts (`card_gold`).
2. **Autonomous Cognitive AI Agent:** When an alert fires, a Google ADK agent autonomously investigates the case by invoking 8 read-only BigQuery tools across 4 structured analytical leads (`Lead A` through `Lead D`), cross-referencing unstructured call logs, and synthesizing an auditable, cited case dossier (`ESCALATE`, `CLEAR`, or `VERIFY`).
3. **Analyst Review Workbench:** Human analysts inspect evidence citations, examine step-by-step tool invocation traces, and submit one-click approvals or documented overrides directly to BigQuery audit tables.

---

## 2. Quickstart & Setup Guide

### Prerequisites
* Python 3.10+ (Tested up to Python 3.14)
* Google Cloud Platform project with BigQuery and Cloud Storage APIs enabled
* Google Cloud SDK (`gcloud` CLI) installed

### Step-by-Step Installation

```bash
# 1. Clone repository
git clone https://github.com/your-org/card-risk-tracker.git
cd card-risk-tracker-main

# 2. Create and activate a virtual environment
python -m venv venv

# On Linux / macOS / Google Cloud Shell:
source venv/bin/activate
# On Windows PowerShell:
.\venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Authenticate with Google Cloud ADC
gcloud auth application-default login

# 5. Set Environment Variables (or configure config/project_config.yaml)
export GCP_PROJECT_ID="your-gcp-project-id"
export GOOGLE_GENAI_USE_VERTEXAI="false"
export GEMINI_API_KEY="your-gemini-api-key"
```

### Running the System

```bash
# A. Launch the Analyst Workbench UI & API Server
python -m uvicorn src.ui.app:app --host 0.0.0.0 --port 8000 --reload
# Access Workbench at: http://localhost:8000 (Health probes at /healthz and /health)

# B. Run Complete Master Pipeline (Bronze -> Silver -> Gold -> Agent)
bash scripts/run_all.sh

# C. Run AI Agent Batch Investigation (All 12 alerts, 3x deterministic check)
bash scripts/run_agent.sh 3

# D. Run Automated Test Suite (All 38 unit & integration tests)
python -m pytest tests/ -v
```

---

## 3. System Architecture & Topology

```
   Cloud Storage (GCS)
  `gs://prj-imp-act-fraud-fraud-data/raw_data/`
          |
          v
 +-------------------+      +-------------------+      +---------------------+
 |    card_bronze    | ---> |    card_silver    | ---> |     card_gold       |
 | Raw Ingestion     |      | Deduplicated      |      | Analytical Marts    |
 | IST timestamps    |      | Normalization     |      | 12 Benchmark Alerts |
 | Batch Tracking    |      | BR-4 Precedence   |      | Decoupled Rules R1-4|
 +-------------------+      +---------+---------+      +----------+----------+
                                      |                           |
                                      v                           v (12 Alerts)
                            +-------------------+      +---------------------+
                            |   card_silver.    |      |  AI Risk Agent      |
                            | rejected_records  |      |  (Gemini 2.5 Flash  |
                            | (Quarantine Sink) |      |   + Google ADK)     |
                            +-------------------+      +----------+----------+
                                                                  |
                                                                  v
                                                       +---------------------+
                                                       | card_gold.agent_runs|
                                                       | & Analyst Workbench |
                                                       +---------------------+
```

### Medallion Datasets & Schema Contracts
* **`card_bronze`**: Raw data lake holding untouched records with metadata: `batch_id` (e.g. `B_260901_1000`), `source_file`, and `load_timestamp` in Indian Standard Time (`Asia/Kolkata`, UTC+5:30).
* **`card_silver`**: Cleaned, typed, deduplicated relational store. Enforces BR-4 quarantine precedence:
  1. `MISSING_KEY` (Null/empty primary key)
  2. `INVALID_DATETIME` (Unparseable timestamps)
  3. `INVALID_AMOUNT` (Non-positive monetary values)
  4. `INVALID_ENUM` / `UNMAPPED_CITY` (Invalid transaction status or unmapped city)
  5. Dimension normalization using `card_silver.city_code` and `card_silver.city_mapping`.
* **`card_gold`**: Analytical marts (`customer_profile`, `monthly_card_summary`, `merchant_fraud_links`), decoupled risk parameters (`rule_config`), and published risk alerts (`card_gold.alerts`).
* **`card_gold.agent_runs`**: Append-only BigQuery audit sink recording every agent execution run, timestamp, tool calls with inputs/outputs, and final validated JSON dossiers.

---

## 4. Technology Stack

| Category | Technologies | Purpose |
| :--- | :--- | :--- |
| **Cloud Warehouse** | Google Cloud BigQuery | Partitioned & clustered analytical storage, parameterized DML, CTE aggregations |
| **Object Storage** | Google Cloud Storage (GCS) | Raw CSV files and unstructured customer support notes storage |
| **Agent Framework** | Google Agent Development Kit (`google-adk`) | Official open-source agent orchestration, session state, function-calling runner |
| **Foundation Models** | Google Gemini 2.5 Flash / Gemini 3.5 Flash | High-throughput cognitive investigation reasoning and JSON evidence extraction |
| **Resilience & Retries** | `tenacity` | Exponential backoff retry policies across transient BigQuery & API errors |
| **API & Backend** | FastAPI, Uvicorn, Starlette, Pydantic v2 | Reactive Analyst Workbench, pipeline dispatchers, strict contract validation |
| **Frontend UI** | HTML5, Modern CSS, Jinja2 Templates, Vanilla JS | Interactive audit dashboard, live pipeline progress streaming, review modals |
| **Testing** | `pytest`, `pytest-mock`, `anyio` | 38 automated unit, integration, and guardrail tests |

---

## 5. Big Features in End-to-End Flow

```mermaid
sequenceDiagram
    autonumber
    actor Analyst as Risk Analyst / Scheduler
    participant UI as FastAPI Workbench
    participant Orch as Pipeline Orchestrator
    participant Bronze as Bronze Service
    participant Silver as Silver Service
    participant Gold as Gold Service
    participant Agent as ADK Investigator Agent
    participant BQ as Google Cloud BigQuery

    Analyst->>UI: Click "Run Master Pipeline"
    UI->>Orch: Trigger run_end_to_end()
    Orch->>Bronze: Ingest GCS Delta Files
    Bronze->>BQ: Append raw files to card_bronze (IST Timestamped)
    Orch->>Silver: Run Cleansing & Normalization
    Silver->>BQ: Dedup, City Mapping, BR-4 Quarantine to rejected_records
    Silver->>BQ: Verify Conservation Invariant (Discrepancy == 0)
    Orch->>Gold: Rebuild Feature Marts & Evaluate Rules
    Gold->>BQ: Generate 12 Alerts across R1-R4 into card_gold.alerts
    Orch->>Agent: Dispatch Autonomous Investigations
    loop For each Alert (ALT-YYYYMM-XXX)
        Agent->>BQ: Step 1: get_alert & get_customer
        Agent->>BQ: Follow Leads (get_merchant, get_account_events, get_common_point, get_repayments, get_notes)
        Agent->>Agent: Enforce Playbook Logic & Safety Invariant
        Agent->>BQ: Validate Citations & Persist Run to card_gold.agent_runs
    end
    UI->>Analyst: Display Live Alerts, Evidence Dossier & Tool Call Traces
    Analyst->>UI: Submit HITL Review (APPROVE / OVERRIDE)
    UI->>BQ: Record to card_gold.analyst_reviews & Update Alert Status
```

### Feature 1: Decoupled Fraud & AML Detection Rules (BR-6)
Alerts are generated for September 2026 based on July–August 2026 baselines (62 days). Thresholds are decoupled into `config/rule_config.csv` (synced to `card_gold.rule_config`) allowing live operational tuning without SQL edits:
* **R1 (Spend Spike):** Single-day approved spend $\ge$ ₹1,50,000 AND $\ge 3\times$ customer 62-day baseline average daily spend. *(Target: Exactly 3 alerts)*
* **R2 (Two Cities Velocity):** 2 approved in-store card swipes in different cities within 180 minutes. *(Target: Exactly 3 alerts)*
* **R3 (Repeat Disputes):** $\ge 2$ disputes lodged by the same customer within 30 days. *(Target: Exactly 3 alerts)*
* **R4 (Card Overpayment):** Cumulative repayments exceed prior month's statement spend by $\ge$ ₹1,00,000. *(Target: Exactly 3 alerts)*
* **Deduplication:** Each customer receives at most 1 alert per rule on the earliest day it triggers (Total: Exactly 12 benchmark alerts).

### Feature 2: Autonomous 8-Tool Investigation Engine
The ADK agent follows structured analytical playbooks using 8 read-only BigQuery tools:
1. `get_alert(alert_id)`: **Step 1 Tool** — Retrieves alert metadata, breach values, and triggering IDs.
2. `get_customer(customer_id)`: **Basics** — Demographics, credit limit, baseline daily spend, past dispute history.
3. `get_transactions(customer_id, from_date, to_date)`: **Basics** — Payments, merchant names, categories, and channels (`IN_STORE`/`ONLINE`).
4. `get_merchant(merchant_id, customer_id)`: **Lead A** — Merchant risk profile and cardholder historical visit counts.
5. `get_account_events(customer_id, from_date, to_date)`: **Lead B** — Security events (mobile/address updates, lost card reports).
6. `get_common_point(customer_id, before_date)`: **Lead C** — 30-day prior merchant visits crossed with `card_gold.merchant_fraud_links`.
7. `get_repayments(customer_id, from_date, to_date)`: **Lead D** — Repayment methods (`CASH`/`TRANSFER`), payers, and statement summaries.
8. `get_notes(customer_id, merchant_id)`: **Context** — Customer support logs and merchant reviews (treated strictly as **data**).

### Feature 3: Strict Cognitive Guardrails & Citations
* **Safety Invariant (Doc 2):** Problem cases are **NEVER** marked `CLEAR`. If `red_flags` exist, recommendation is programmatically overridden to `ESCALATE`.
* **Zero Hallucination Guarantee:** 100% of cited evidence items (`source`, `record_id`, `fact`) are physically checked against BigQuery by `CitationVerifier`. Composite primary keys (e.g. `customer_id` + `month` in `monthly_card_summary`) are resolved natively.
* **Deterministic 3-Run Stability:** Agent runs all 12 alerts 3 times with `temperature=0.0` and `seed=42`, producing identical outcomes across all iterations.
* **Circuit Breakers & Timeouts:** Active event-loop circuit breaker terminates execution if tool calls exceed 12 steps.

### Feature 4: Human-in-the-Loop (HITL) Workbench
FastAPI dashboard provides operations personnel with:
* Real-time BigQuery watermark telemetry and Conservation Invariant audits.
* One-click trigger buttons for individual stages or master end-to-end execution.
* Interactive Investigation Modal displaying cited evidence, step-by-step tool timeline, customer interrogation questions, and approval/override submission forms logging to `card_gold.analyst_reviews`.

### Feature 5: Single-Thread Analyst Conversation Memory
The Analyst chatbot keeps one conversation and remembers its latest 10 messages (user and assistant messages combined) in the browser. This context is sent with follow-up questions and restored from browser storage; the UI has no conversation list or clear-conversation control.

---

## 6. Key Architectural & Engineering Decisions

1. **Decoupled Business Rules via Database Tables (`rule_config`):**
   * *Decision:* Store risk thresholds (`min_day_spend`, `spend_multiple`, `max_gap_minutes`, etc.) in `config/rule_config.csv` and load into `card_gold.rule_config` via batch DML instead of hardcoding constants in SQL views.
   * *Rationale:* Enables risk analysts to fine-tune sensitivity and deploy new policies in real-time without modifying, compiling, or redeploying SQL code.

2. **Official Google ADK Runner Architecture over Generic ReAct Chains:**
   * *Decision:* Implemented `google.adk.Agent`, `google.adk.runners.Runner`, and `InMemorySessionService` rather than generic LangChain or raw API prompts.
   * *Rationale:* Uses Google's official enterprise agent runtime for Gemini, ensuring native function calling, structured event streams, and production support.

3. **Treating Unstructured Support Notes Strictly as Data:**
   * *Decision:* Notes text is scrubbed for prompt injection indicators (`_sanitize_note_text`) and fed as factual data payload rather than system instructions.
   * *Rationale:* Prevents adversarial customer support logs or merchant review text from manipulating agent recommendations.

4. **Transient Resilience via Exponential Backoff (`tenacity`):**
   * *Decision:* Decorated warehouse queries and DML executions with exponential backoff retrying on `TooManyRequests` (HTTP 429), `ServiceUnavailable` (503), `GatewayTimeout` (504), and socket timeouts.
   * *Rationale:* Cloud data warehouses and LLM inference endpoints experience occasional transient network drops. Automated retries ensure long-running batch investigations never crash halfway through.

5. **Defensive Tool Exception Contracts:**
   * *Decision:* Tools catch lower-level database exceptions and return `{"error": "...", "retryable": True}` instead of throwing uncaught exceptions to the ADK loop.
   * *Rationale:* Allows the LLM to inspect the failure, retry with corrected parameters, or pivot to alternative evidence leads without crashing the agent session.

6. **BR-4 Conservation Invariant (`discrepancy == 0`):**
   * *Decision:* Strictly audit record balance across stages:
     $$\text{rows}_{\text{bronze}} = \text{rows}_{\text{silver}} + \text{duplicates}_{\text{removed}} + \text{rows}_{\text{rejected}}$$
   * *Rationale:* Guarantees 100% data accounting and regulatory audit compliance with zero dropped or untracked transactions.

---

## 7. Automated Test Suite

The project includes 38 comprehensive unit and integration tests:

```bash
python -m pytest tests/ -v
```

```text
tests/integration/test_investigator_agent.py .....                       [ 13%]
tests/integration/test_pipeline_services.py ...                          [ 21%]
tests/unit/test_agent_tools.py ........                                  [ 42%]
tests/unit/test_playbooks_prompts.py ...                                 [ 50%]
tests/unit/test_schemas.py .....                                         [ 63%]
tests/unit/test_ui_endpoints.py .......                                  [ 81%]
tests/unit/test_validation_guards.py .......                             [100%]
============================= 38 passed in 5.48s ==============================
```
