"""
src/ui/app.py
Card Risk Tracker - FastAPI investigation reports and existing pipeline APIs.
"""

import os
import sys
import json
import logging
from collections import deque
from typing import Dict, Any, List, Optional, Literal
from datetime import datetime, timezone, timedelta
from contextlib import asynccontextmanager
from google.cloud import bigquery
from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field , model_validator 

from src.warehouse.bq_client import get_bq_client
from src.pipeline.orchestrator import PipelineOrchestrator
from src.pipeline.watermark_service import WatermarkService
from src.agents.orchestration.runner import ensure_agent_runs_table
from src.analytics import (
    AnalystChatRequest,
    AnalystChatResponse,
    get_analyst_service,
    get_analytics_bq_client,
    get_metadata_catalog,
    SQLSafetyValidator,
)
from src.chatbot.api import copilot_router

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("card_risk.ui.app")

# In-memory ring buffer for Pipeline Control live terminal
_pipeline_logs: deque = deque(maxlen=400)


class _MemoryLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _pipeline_logs.append(self.format(record))
        except Exception:
            pass


_mem_handler = _MemoryLogHandler()
_mem_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S"))
logging.getLogger().addHandler(_mem_handler)

# Lazy-loaded singletons for pipeline orchestrator and watermark service
_orchestrator: Optional[PipelineOrchestrator] = None
_watermark: Optional[WatermarkService] = None


def get_orchestrator() -> PipelineOrchestrator:
    global _orchestrator
    if _orchestrator is None:
        _orchestrator = PipelineOrchestrator()
    return _orchestrator


def get_watermark() -> WatermarkService:
    global _watermark
    if _watermark is None:
        _watermark = WatermarkService()
    return _watermark


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Ensures BigQuery state tracking and control tables exist on server startup."""
    try:
        get_watermark().ensure_control_tables()
        logger.info("BigQuery watermark and control tables initialized on startup.")
    except Exception as e:
        logger.warning(f"Startup table verification warning: {e}")
    yield


app = FastAPI(
    title="Card Risk Tracker Workbench",
    description="Interactive control plane and monitoring interface for Medallion pipeline and AI Agent",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(copilot_router)

# Template directory setup
TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Silences browser favicon requests."""
    return Response(status_code=204)


@app.get("/healthz")
@app.get("/health")
async def health_check():
    """Service liveness probe for orchestration and container health monitoring."""
    return JSONResponse(content={
        "status": "HEALTHY",
        "service": "card-risk-tracker-workbench",
        "version": "2.0.0",
        "timestamp_ist": datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M:%S IST")
    })


class TriggerRequest(BaseModel):
    batch_id: Optional[str] = None
    iterations: Optional[int] = 1
    single_alert_id: Optional[str] = None
    only_pending: Optional[bool] = True


class ReviewSubmission(BaseModel):
    action: Literal["APPROVE", "OVERRIDE"]
    final_verdict: Literal["CLEAR", "VERIFY", "ESCALATE"]
    run_key: str = Field(min_length=1, max_length=256)
    notes: str = Field(default="", max_length=4000)
    reviewer: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_review(self):
        self.run_key = self.run_key.strip()
        self.notes = self.notes.strip()
        self.reviewer = self.reviewer.strip()
        if not self.run_key or not self.reviewer:
            raise ValueError("A report and reviewer are required.")
        if self.action == "OVERRIDE" and not self.notes:
            raise ValueError("An override requires justification.")
        return self


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    """Renders the investigation report library."""
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/status")
async def get_pipeline_status():
    """Returns consolidated watermark, batch, and discrepancy counts."""
    try:
        summary = get_watermark().get_pipeline_summary()
        return JSONResponse(content=summary)
    except Exception as e:
        logger.error(f"Error fetching pipeline summary: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/alerts")
async def get_recent_alerts():
    """Retrieves all current alerts joined with their latest agent investigation outcome."""
    query = """
    SELECT 
      a.alert_id,
      a.customer_id,
      a.rule_id,
      CAST(a.alert_date AS STRING) AS alert_date,
      a.status,
      a.batch_id,
      r.recommendation,
      r.confidence,
      FORMAT_TIMESTAMP('%Y-%m-%d %H:%M:%S IST', r.run_time, 'Asia/Kolkata') AS run_time_ist
    FROM `card_gold.alerts` a
    LEFT JOIN (
      SELECT alert_id, recommendation, confidence, run_time
      FROM `card_gold.agent_runs`
      WHERE recommendation != 'FAILED'
      QUALIFY ROW_NUMBER() OVER(PARTITION BY alert_id ORDER BY run_time DESC) = 1
    ) r ON a.alert_id = r.alert_id
    ORDER BY a.alert_id ASC
    """
    try:
        bq = get_bq_client()
        rows = bq.execute_query(query)
        return JSONResponse(content=rows)
    except Exception:
        logger.exception("Could not load alerts list")
        raise HTTPException(status_code=503, detail="Unable to load investigation reports.")


@app.get("/api/alerts/{alert_id}")
async def get_alert_detail(alert_id: str):
    """Retrieves full details of an alert including tool calls and evidence dossier from agent_runs."""
    bq = get_bq_client()
    clean_id = alert_id.strip()
    alert_query = """
    SELECT 
      alert_id,
      customer_id,
      rule_id,
      CAST(alert_date AS STRING) AS alert_date,
      CAST(observed_value AS FLOAT64) AS observed_value,
      CAST(threshold_value AS FLOAT64) AS threshold_value,
      triggering_ids,
      status,
      batch_id,
      FORMAT_DATETIME('%Y-%m-%d %H:%M:%S', load_timestamp) AS load_timestamp
    FROM `card_gold.alerts`
    WHERE alert_id = @alert_id
    LIMIT 1
    """
    params = [bigquery.ScalarQueryParameter("alert_id", "STRING", clean_id)]
    alert_rows = bq.execute_query(alert_query, parameters=params)
    if not alert_rows:
        raise HTTPException(status_code=404, detail=f"Alert '{clean_id}' not found.")

    alert_data = dict(alert_rows[0])

    # Query latest agent run
    run_query = f"""
    SELECT
      {_RUN_KEY_SQL} AS run_key,
      run_number,
      FORMAT_TIMESTAMP('%Y-%m-%d %H:%M:%S IST', run_time, 'Asia/Kolkata') AS run_time_ist,
      recommendation,
      confidence,
      TO_JSON_STRING(tool_calls) AS tool_calls_json,
      TO_JSON_STRING(output_json) AS output_json_str
    FROM `card_gold.agent_runs`
    WHERE alert_id = @alert_id AND recommendation != 'FAILED'
    ORDER BY run_time DESC , run_key DESC
    LIMIT 1
    """
    run_rows = bq.execute_query(run_query, parameters=params)
    if run_rows:
        run = run_rows[0]
        tool_calls = []
        dossier = None
        if run.get("tool_calls_json"):
            try:
                tool_calls = json.loads(run["tool_calls_json"])
            except Exception:
                pass
        try:
            dossier = json.loads(run["output_json_str"])
        except (KeyError, TypeError, json.JSONDecodeError):
            logger.exception("Could not parse investigation dossier for alert %s", clean_id)
            raise HTTPException(status_code=500, detail="Unable to read the investigation report.")
        if not isinstance(dossier, dict):
            logger.error("Investigation dossier for alert %s is not a JSON object", clean_id)
            raise HTTPException(status_code=500, detail="Unable to read the investigation report.")

        alert_data["latest_run"] = {
            "run_key":run.get("run_key"),
            "run_number": run.get("run_number"),
            "run_time_ist": run.get("run_time_ist"),
            "recommendation": run.get("recommendation"),
            "confidence": run.get("confidence"),
            "tool_calls": tool_calls,
            "dossier": dossier,
        }
    else:
        alert_data["latest_run"] = None

    return JSONResponse(content=alert_data)


@app.get("/api/evalhub/investigate")
def get_evalhub_investigation(run_id: str = Query(..., min_length=1, max_length=128)):
    """Return the saved dossier for one completed agent run."""
    clean_id = run_id.strip()
    if not clean_id:
        raise HTTPException(status_code=422, detail="run_id must not be blank.")

    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    query = f"""
    SELECT recommendation, run_status, TO_JSON_STRING(output_json) AS output_json_str
    FROM `{table_id}`
    WHERE run_id = @run_id
    LIMIT 1
    """
    try:
        rows = get_bq_client().execute_query(
            query, parameters=[bigquery.ScalarQueryParameter("run_id", "STRING", clean_id)]
        )
    except Exception:
        logger.exception("Could not retrieve agent run %s for EvalHub", clean_id)
        raise HTTPException(status_code=503, detail="Unable to retrieve the agent run.")
    if not rows:
        raise HTTPException(status_code=404, detail="Agent run not found.")
    if len(rows) != 1:
        logger.error("Multiple agent runs found for run_id %s", clean_id)
        raise HTTPException(status_code=500, detail="Agent run ID is not unique.")
    run = rows[0]
    if run.get("recommendation") == "FAILED" or run.get("run_status") not in (None, "completed"):
        raise HTTPException(status_code=409, detail="Agent run is not completed.")

    try:
        dossier = json.loads(run["output_json_str"])
        if not isinstance(dossier, dict) or not isinstance(dossier.get("recommendation"), str):
            raise ValueError("Stored dossier must be an object with a recommendation.")
    except (KeyError, TypeError, ValueError):
        logger.exception("Invalid saved dossier for agent run %s", clean_id)
        raise HTTPException(status_code=500, detail="Unable to read the investigation dossier.")
    return dossier



_RUN_KEY_SQL = """COALESCE(run_id, CONCAT('legacy-', TO_HEX(SHA256(
    CONCAT(alert_id, '|', CAST(run_time AS STRING), '|', CAST(run_number AS STRING))
))))"""


def _admin_json(value: Any, expected_type: type) -> Any:
    if value is None:
        return None
    try:
        decoded = json.loads(value)
        if decoded is not None and not isinstance(decoded, expected_type):
            raise ValueError("Unexpected execution metrics JSON shape")
        return decoded
    except (ValueError, TypeError):
        logger.exception("Could not parse stored investigation metrics")
        raise HTTPException(status_code=500, detail="Unable to read investigation metrics.")


@app.get("/api/admin/investigations")
def get_admin_investigations(
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    alert_id: str = Query("", max_length=128),
):
    """Lists every investigation run, including failed and historical runs."""
    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    query = f"""
    SELECT {_RUN_KEY_SQL} AS run_key, alert_id, run_number, recommendation, confidence,
      COALESCE(run_status, 'not_recorded') AS run_status,
      FORMAT_TIMESTAMP('%Y-%m-%d %H:%M:%S IST', run_time, 'Asia/Kolkata') AS run_time_ist,
      duration_ms,
      TO_JSON_STRING(JSON_REMOVE(execution_metrics, '$.model_calls')) AS metrics_json
    FROM `{table_id}`
    WHERE @alert_id = '' OR STRPOS(LOWER(alert_id), LOWER(@alert_id)) > 0
    ORDER BY run_time DESC, run_key DESC
    LIMIT @limit OFFSET @offset
    """
    params = [
        bigquery.ScalarQueryParameter("limit", "INT64", limit + 1),
        bigquery.ScalarQueryParameter("offset", "INT64", offset),
        bigquery.ScalarQueryParameter("alert_id", "STRING", alert_id.strip()),
    ]
    try:
        ensure_agent_runs_table()
        rows = get_bq_client().execute_query(query, parameters=params)
    except Exception:
        logger.exception("Could not load Admin Panel investigations")
        raise HTTPException(status_code=503, detail="Unable to load investigation metrics.")
    runs = []
    for row in rows[:limit]:
        run = dict(row)
        run["execution_metrics"] = _admin_json(run.pop("metrics_json", None), dict)
        runs.append(run)
    return {
        "investigations": runs,
        "next_offset": offset + limit if len(rows) > limit else None,
    }


@app.get("/api/admin/batch-averages")
def get_admin_batch_averages(limit: int = Query(100 , ge = 1 , le = 500)):
    """Returns average token usage and duration grouped by investigation batch."""
    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    total_tokens = "SAFE_CAST(JSON_VALUE(execution_metrics, '$.token_totals.total_tokens') AS FLOAT64)"
    query = f"""
    SELECT
      batch_id,
      COUNT(*) AS investigation_count,
      COUNTIF({total_tokens} IS NOT NULL) AS token_sample_count,
      AVG({total_tokens}) AS avg_total_tokens,
      COUNTIF(duration_ms IS NOT NULL) AS duration_sample_count,
      AVG(duration_ms) AS avg_duration_ms
    FROM `{table_id}`
    GROUP BY batch_id
    ORDER BY MAX(run_time) DESC, batch_id DESC
    LIMIT @limit
    """
    try:
        ensure_agent_runs_table()
        rows = get_bq_client().execute_query(
            query,
            parameters=[bigquery.ScalarQueryParameter("limit", "INT64", limit)],
        )
    except Exception:
        logger.exception("Could not load Admin Panel batch averages")
        raise HTTPException(status_code=503, detail="Unable to load batch averages.")
    return {"batches": [dict(row) for row in rows]}


@app.get("/api/admin/investigations/{run_key}")
def get_admin_investigation(run_key: str):
    """Returns per-model-request usage and per-tool timings for one run."""
    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    query = f"""
    SELECT {_RUN_KEY_SQL} AS run_key, alert_id, run_number, recommendation, confidence,
      COALESCE(run_status, 'not_recorded') AS run_status,
      FORMAT_TIMESTAMP('%Y-%m-%d %H:%M:%S IST', run_time, 'Asia/Kolkata') AS run_time_ist,
      duration_ms, TO_JSON_STRING(execution_metrics) AS metrics_json,
      TO_JSON_STRING(tool_calls) AS tool_calls_json
    FROM `{table_id}`
    WHERE {_RUN_KEY_SQL} = @run_key
    LIMIT 1
    """
    try:
        ensure_agent_runs_table()
        rows = get_bq_client().execute_query(
            query, parameters=[bigquery.ScalarQueryParameter("run_key", "STRING", run_key)],
        )
    except Exception:
        logger.exception("Could not load Admin Panel investigation %s", run_key)
        raise HTTPException(status_code=503, detail="Unable to load investigation metrics.")
    if not rows:
        raise HTTPException(status_code=404, detail="Investigation run not found.")
    run = dict(rows[0])
    run["execution_metrics"] = _admin_json(run.pop("metrics_json", None), dict)
    run["tool_calls"] = _admin_json(run.pop("tool_calls_json", None), list)
    return run


@app.post("/api/alerts/{alert_id}/review")
async def review_alert(alert_id: str, submission: ReviewSubmission):
    """
    Week 3 Acceptance: Submits human-in-the-loop analyst approval or override with audit notes.
    Updates alert workflow status and logs audit entry.
    """
    bq = get_bq_client()
    clean_id = alert_id.strip()
    now_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M:%S")

    # 1. Ensure analyst reviews tracking table exists
    ensure_reviews_table = """
    CREATE TABLE IF NOT EXISTS `card_gold.analyst_reviews` (
      alert_id STRING NOT NULL OPTIONS(description = 'Target alert identifier'),
      action STRING NOT NULL OPTIONS(description = 'APPROVE or OVERRIDE'),
      final_verdict STRING NOT NULL OPTIONS(description = 'Final verdict: CLEAR, VERIFY, or ESCALATE'),
      notes STRING NOT NULL OPTIONS(description = 'Analyst review justification notes'),
      reviewer STRING NOT NULL OPTIONS(description = 'Reviewer username'),
      reviewed_at DATETIME NOT NULL OPTIONS(description = 'IST timestamp of review submission'),
      run_key STRING,
      agent_recommendation STRING
    )
    """
    try:
        bq.execute_query(ensure_reviews_table)
        bq.execute_query("""
        ALTER TABLE `card_gold.analyst_reviews`
          ADD COLUMN IF NOT EXISTS run_key STRING,
          ADD COLUMN IF NOT EXISTS agent_recommendation STRING
        """)
    except Exception:
        logger.exception("Could not prepare analyst reviews table")
        raise HTTPException(status_code=503, detail="Unable to prepare review audit storage.")

    review_sql = f"""
    DECLARE current_run_key STRING;
    DECLARE current_recommendation STRING;
    DECLARE outcome STRING DEFAULT 'SUCCESS';
    BEGIN TRANSACTION;
    SET (current_run_key, current_recommendation) = (
      SELECT AS STRUCT {_RUN_KEY_SQL}, recommendation
      FROM `card_gold.agent_runs`
      WHERE alert_id = @alert_id AND recommendation != 'FAILED'
      ORDER BY run_time DESC, {_RUN_KEY_SQL} DESC
      LIMIT 1
    );
    IF NOT EXISTS (SELECT 1 FROM `card_gold.alerts` WHERE alert_id = @alert_id) THEN
      SET outcome = 'NOT_FOUND';
    ELSEIF current_run_key IS NULL OR current_run_key != @run_key THEN
      SET outcome = 'STALE';
    ELSEIF ( @action = 'APPROVE' AND @final_verdict != current_recommendation )
        OR ( @action = 'OVERRIDE' AND @final_verdict = current_recommendation ) THEN
      SET outcome = 'INVALID_DECISION';
    ELSE
      INSERT INTO `card_gold.analyst_reviews`
        (alert_id, action, final_verdict, notes, reviewer, reviewed_at, run_key, agent_recommendation)
      VALUES (@alert_id, @action, @final_verdict, @notes, @reviewer, DATETIME(@reviewed_at),
        current_run_key, current_recommendation);
      UPDATE `card_gold.alerts` SET status = @status WHERE alert_id = @alert_id;
    END IF;
    COMMIT TRANSACTION;
    SELECT outcome;
    """
    status_val = f"REVIEWED_{submission.final_verdict}"
    rev_params = [
        bigquery.ScalarQueryParameter("alert_id", "STRING", clean_id),
        bigquery.ScalarQueryParameter("action", "STRING", submission.action),
        bigquery.ScalarQueryParameter("final_verdict", "STRING", submission.final_verdict),
        bigquery.ScalarQueryParameter("run_key", "STRING", submission.run_key),
        bigquery.ScalarQueryParameter("notes", "STRING", submission.notes),
        bigquery.ScalarQueryParameter("reviewer", "STRING", submission.reviewer),
        bigquery.ScalarQueryParameter("reviewed_at", "STRING", now_ist),
        bigquery.ScalarQueryParameter("status", "STRING", status_val),
    ]
    try:
        bq.execute_query(insert_review, parameters=rev_params)
    except Exception as e:
        logger.warning(f"Could not record analyst review: {e}")

    try:
        rows = bq.execute_query(review_sql, parameters=rev_params)
    except Exception:
        logger.exception("Could not submit analyst review for %s", clean_id)
        raise HTTPException(status_code=503, detail="Unable to save the review and update the alert.")
    outcome = rows[0].get("outcome") if rows else None
    if outcome == "NOT_FOUND":
        raise HTTPException(status_code=404, detail="Alert not found.")
    if outcome == "STALE":
        raise HTTPException(status_code=409, detail="The report has changed. Reload it before reviewing.")
    if outcome == "INVALID_DECISION":
        raise HTTPException(status_code=422, detail="Approval must match the recommendation; an override must differ.")
    if outcome != "SUCCESS":
        logger.error("Unexpected review transaction result for %s: %r", clean_id, outcome)
        raise HTTPException(status_code=503, detail="Unable to confirm the review was saved.")

    return JSONResponse(content={
        "status": "SUCCESS",
        "alert_id": clean_id,
        "action": submission.action.upper(),
        "final_verdict": submission.final_verdict.upper(),
        "new_status": status_val,
        "reviewed_at": now_ist,
    })


@app.get("/api/pipeline/logs")
async def get_pipeline_logs():
    """Returns recent server/pipeline log lines for the Pipeline Control terminal."""
    return JSONResponse(content={"logs": list(_pipeline_logs)})


@app.post("/api/pipeline/bronze")
async def trigger_bronze(req: Optional[TriggerRequest] = None):
    """Triggers Stage 1: GCS Delta Ingestion into Bronze."""
    try:
        custom_batch = req.batch_id if req else None
        res = await run_in_threadpool(get_orchestrator().run_stage_bronze, custom_batch_id=custom_batch)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"Bronze ingestion error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pipeline/silver")
async def trigger_silver(req: Optional[TriggerRequest] = None):
    """Triggers Stage 2: Silver Cleansing, Quarantine and BR-4 Invariant Check."""
    try:
        batch_id = req.batch_id if req else None
        res = await run_in_threadpool(get_orchestrator().run_stage_silver, batch_id=batch_id)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"Silver processing error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pipeline/gold")
async def trigger_gold(req: Optional[TriggerRequest] = None):
    """Triggers Stage 3: Gold Analytical Marts & Rule Evaluation."""
    try:
        batch_id = req.batch_id if req else None
        res = await run_in_threadpool(get_orchestrator().run_stage_gold, batch_id=batch_id)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"Gold processing error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pipeline/agent")
async def trigger_agent(req: Optional[TriggerRequest] = None):
    """Triggers Stage 4: AI Card Risk Investigation Agent for pending alerts."""
    try:
        iterations = req.iterations if req and req.iterations else 1
        single_alert = req.single_alert_id if req else None
        only_pending = req.only_pending if req and req.only_pending is not None else True
        res = await run_in_threadpool(
            get_orchestrator().run_stage_agent,
            iterations=iterations,
            single_alert_id=single_alert,
            only_pending=only_pending,
            batch_id=req.batch_id if req else None,
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"Agent investigation error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pipeline/run-all")
async def trigger_master_pipeline(req: Optional[TriggerRequest] = None):
    """Triggers Full End-to-End Execution: Bronze -> Silver -> Gold -> Agent."""
    try:
        custom_batch = req.batch_id if req else None
        iterations = req.iterations if req and req.iterations else 1
        res = await run_in_threadpool(
            get_orchestrator().run_end_to_end,
            custom_batch_id=custom_batch,
            iterations=iterations,
        )
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"End-to-end execution error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ==============================================================================
# AI Analyst Chatbot Endpoints
# ==============================================================================

class ValidateSqlRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=5000)
    request_limit: Optional[int] = Field(default=100, ge=1, le=500)


@app.post("/api/analyst/chat", response_model=AnalystChatResponse)
def analyst_chat(request: AnalystChatRequest) -> AnalystChatResponse:
    """
    Conversational analytics endpoint for business analysts.
    Understands questions in natural language, performs intent/ambiguity detection,
    generates BigQuery SQL, executes via dedicated read-only client,
    and returns business-friendly summaries and data highlights.
    """
    try:
        service = get_analyst_service()
        response = service.process_question(request)
        return response
    except Exception as e:
        logger.exception("Error processing analyst chat question")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/analyst/catalog")
def get_analyst_catalog():
    """Returns available tables, schemas, and descriptions for table awareness."""
    try:
        catalog = get_metadata_catalog()
        tables_data = [t.model_dump() for t in catalog.tables.values()]
        return JSONResponse(content={"tables": tables_data})
    except Exception as e:
        logger.exception("Error loading analyst catalog")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/analyst/history")
def get_analyst_history(limit: int = Query(50, ge=1, le=100)):
    """Returns observability logs of recent analyst queries with PII masked."""
    try:
        client = get_analytics_bq_client()
        metrics = client.get_audit_history(limit=limit)
        return JSONResponse(content={"history": [m.model_dump() for m in metrics]})
    except Exception as e:
        logger.exception("Error retrieving analyst query history")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/analyst/validate-sql")
def validate_analyst_sql(request: ValidateSqlRequest):
    """Validates query safety and reports allowed vs forbidden operations."""
    try:
        validator = SQLSafetyValidator()
        res = validator.validate(request.sql, request_limit=request.request_limit or 100)
        return JSONResponse(content=res.model_dump())
    except Exception as e:
        logger.exception("Error validating SQL")
        raise HTTPException(status_code=400, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
