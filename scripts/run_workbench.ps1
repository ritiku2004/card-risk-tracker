# ==============================================================================
# run_workbench.ps1
# Starts the Card Risk Tracker & AI Analyst Workbench locally
# ==============================================================================

# 1. Resolve project from gcloud if not explicitly set
if (-not $env:GCP_PROJECT_ID) {
    try {
        $gcloudProject = (gcloud config get-value project 2>$null).Trim()
        if ($gcloudProject -and $gcloudProject -ne "(unset)") {
            $env:GCP_PROJECT_ID = $gcloudProject
            Write-Host "Auto-detected GCP Project: $env:GCP_PROJECT_ID" -ForegroundColor Cyan
        }
    } catch {}
}

Write-Host "Launching Analyst Workbench on http://localhost:8000 ..." -ForegroundColor Green
.\.venv\Scripts\python.exe -m uvicorn src.ui.app:app --host 0.0.0.0 --port 8000 --reload
