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

# Execute batch investigation runner (defaults to 1 iteration for demo/testing, or 3 for full acceptance milestone)
ITERATIONS="${1:-1}"
echo "Running investigations with ${ITERATIONS} iteration(s)..."

python3 -m src.agents.orchestration.runner "$@" || python -m src.agents.orchestration.runner "$@"

echo "=================================================================="
echo " AI Agent investigations complete. Results logged to card_gold.agent_runs"
echo "=================================================================="
