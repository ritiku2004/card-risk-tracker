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

echo "=================================================================="
echo " Starting AI Card Risk Investigation Agent (Google ADK Runner)"
echo " Environment: ${ENVIRONMENT:-production}"
echo " Timezone: Asia/Kolkata (IST)"
echo " Timestamp: $(date '+%Y-%m-%d %H:%M:%S')"
echo "=================================================================="

# Ensure PYTHONPATH includes project root
export PYTHONPATH="${PYTHONPATH:-.}"

# Ensure Vertex AI mode is active for Google Cloud Platform environments
export GOOGLE_GENAI_USE_VERTEXAI="${GOOGLE_GENAI_USE_VERTEXAI:-true}"
export GOOGLE_CLOUD_PROJECT="${GOOGLE_CLOUD_PROJECT:-prj-imp-act-fraud}"
export GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-us-central1}"

# Execute batch investigation runner
ITERATIONS="${1:-1}"
echo "Running investigations with ${ITERATIONS} iteration(s)..."

python3 -c "from src.agents.orchestration import run_batch_investigations; run_batch_investigations(iterations=${ITERATIONS})" || \
python -c "from src.agents.orchestration import run_batch_investigations; run_batch_investigations(iterations=${ITERATIONS})"

echo "=================================================================="
echo " AI Agent investigations complete. Results logged to card_gold.agent_runs"
echo "=================================================================="
