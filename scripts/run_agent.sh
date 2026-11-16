#!/usr/bin/env bash
# ==============================================================================
# run_agent.sh
# Executes AI Card Risk Investigation Agent (Weeks 2-3)
# - Loops through all 12 alerts in card_gold.alerts
# - Runs official Google ADK Runner with Gemini 2.5 Flash
# - Enforces citation existence in BigQuery
# - Saves full execution trace to card_gold.agent_runs
# ==============================================================================

set -euo pipefail

export TZ="Asia/Kolkata"

echo "=================================================================="
echo " Starting AI Card Risk Investigation Agent (Google ADK Runner)"
echo " Environment: ${ENVIRONMENT:-production}"
echo " Timezone: Asia/Kolkata (IST)"
echo " Timestamp: $(date '+%Y-%m-%d %H:%M:%S IST')"
echo "=================================================================="

# Ensure PYTHONPATH includes project root
export PYTHONPATH="${PYTHONPATH:-.}"

# Ensure Vertex AI mode is active for Google Cloud Platform environments
export GOOGLE_GENAI_USE_VERTEXAI="${GOOGLE_GENAI_USE_VERTEXAI:-true}"
export GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT:-prj-imp-act-fraud}"
export GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-asia-south1}"

# Execute batch investigation runner
# Usage:
#   bash scripts/run_agent.sh              -> Runs 1 iteration over all 12 alerts
#   bash scripts/run_agent.sh 3            -> Runs 3 iterations over all 12 alerts
#   bash scripts/run_agent.sh 1 ALT-202609-001 -> Runs 1 iteration on single alert
ITERATIONS="${1:-1}"
ALERT_ID="${2:-}"

if command -v python3 >/dev/null 2>&1; then
  PYTHON_BIN="python3"
elif command -v python >/dev/null 2>&1; then
  PYTHON_BIN="python"
else
  echo "Error: neither python3 nor python is available." >&2
  exit 127
fi

if [ -n "${ALERT_ID}" ]; then
  echo "Running investigation for single alert: ${ALERT_ID} (${ITERATIONS} iteration(s))..."
  "${PYTHON_BIN}" -c "from src.agents.orchestration import run_batch_investigations; run_batch_investigations(iterations=${ITERATIONS}, single_alert_id='${ALERT_ID}')"
else
  echo "Running investigations with ${ITERATIONS} iteration(s)..."
  "${PYTHON_BIN}" -c "from src.agents.orchestration import run_batch_investigations; run_batch_investigations(iterations=${ITERATIONS})"
fi


echo "=================================================================="
echo " AI Agent investigations complete. Results logged to card_gold.agent_runs"
echo "=================================================================="
