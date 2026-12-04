# ==============================================================================
# run_all.ps1
# End-to-End Orchestrator for Card Risk Tracker on Windows via Google Cloud SDK
# ==============================================================================
param (
    [string]$CustomBatchId = ""
)

$ErrorActionPreference = "Stop"

# 1. Determine Project ID from environment or gcloud config
if (-not $env:GCP_PROJECT_ID) {
    try {
        $gcloudProject = (gcloud config get-value project 2>$null).Trim()
        if ($gcloudProject -and $gcloudProject -ne "(unset)") {
            $env:GCP_PROJECT_ID = $gcloudProject
            Write-Host "Auto-detected GCP Project: $env:GCP_PROJECT_ID" -ForegroundColor Cyan
        }
    } catch {}
}

# 2. Check ADC credentials
Write-Host "--> Checking Google Cloud Application Default Credentials..." -ForegroundColor Cyan
try {
    .\.venv\Scripts\python.exe -c "import google.auth; creds, proj = google.auth.default(); print('ADC OK. Project:', proj or '$env:GCP_PROJECT_ID')"
} catch {
    Write-Warning "ADC credentials missing. Please run: gcloud auth application-default login"
    exit 1
}

# 3. Execute End-to-End Pipeline via Python Orchestrator
Write-Host "--> Starting Medallion Pipeline (Bronze -> Silver -> Gold -> Agent)..." -ForegroundColor Green
$cmd = "from src.pipeline.orchestrator import PipelineOrchestrator; p = PipelineOrchestrator(); res = p.run_end_to_end(custom_batch_id='$CustomBatchId'); print('Pipeline Complete:', res.get('status'))"

.\.venv\Scripts\python.exe -c $cmd

Write-Host "Pipeline execution finished successfully!" -ForegroundColor Green
