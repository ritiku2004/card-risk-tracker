"""
src/ui/app.py
Card Risk Tracker - FastAPI Review Screen & Pipeline Workbench.
Provides interactive web controls for:
  - Master End-to-End Pipeline Trigger
  - Granular Step Buttons (Bronze Ingestion, Silver Cleansing, Gold Marts, AI Agent)
  - Real-time BigQuery Watermark & Invariant Audit Metrics
  - Live Alert Review Table
"""

import os
import sys
import logging
from typing import Dict, Any, List, Optional
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from src.warehouse.bq_client import get_bq_client
from src.pipeline.orchestrator import PipelineOrchestrator
from src.pipeline.watermark_service import WatermarkService

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("card_risk.ui.app")

# Initialize pipeline orchestrator and watermark service
orchestrator = PipelineOrchestrator()
watermark = WatermarkService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Ensures BigQuery state tracking and control tables exist on server startup."""
    try:
        watermark.ensure_control_tables()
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

# Template directory setup
TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "templates")
templates = Jinja2Templates(directory=TEMPLATES_DIR)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    """Silences browser favicon requests."""
    return Response(status_code=204)


class TriggerRequest(BaseModel):
    batch_id: Optional[str] = None
    iterations: Optional[int] = 1
    single_alert_id: Optional[str] = None


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    """Renders the main Workbench control dashboard."""
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/api/status")
async def get_pipeline_status():
    """Returns consolidated watermark, batch, and discrepancy counts."""
    try:
        summary = watermark.get_pipeline_summary()
        return JSONResponse(content=summary)
    except Exception as e:
        logger.error(f"Error fetching pipeline summary: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@app.get("/api/alerts")
async def get_recent_alerts():
    """Retrieves all current alerts joined with their latest agent investigation outcome."""
    bq = get_bq_client()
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
      QUALIFY ROW_NUMBER() OVER(PARTITION BY alert_id ORDER BY run_time DESC) = 1
    ) r ON a.alert_id = r.alert_id
    ORDER BY a.alert_id ASC
    """
    try:
        rows = bq.execute_query(query)
        return JSONResponse(content=rows)
    except Exception as e:
        logger.warning(f"Could not load alerts list: {e}")
        return JSONResponse(content=[])


@app.post("/api/pipeline/bronze")
async def trigger_bronze(req: Optional[TriggerRequest] = None):
    """Triggers Stage 1: GCS Delta Ingestion into Bronze."""
    try:
        custom_batch = req.batch_id if req else None
        res = orchestrator.run_stage_bronze(custom_batch_id=custom_batch)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"Bronze ingestion error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pipeline/silver")
async def trigger_silver(req: Optional[TriggerRequest] = None):
    """Triggers Stage 2: Silver Cleansing, Quarantine and BR-4 Invariant Check."""
    try:
        batch_id = req.batch_id if req else None
        res = orchestrator.run_stage_silver(batch_id=batch_id)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"Silver processing error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/pipeline/gold")
async def trigger_gold(req: Optional[TriggerRequest] = None):
    """Triggers Stage 3: Gold Analytical Marts & Rule Evaluation."""
    try:
        batch_id = req.batch_id if req else None
        res = orchestrator.run_stage_gold(batch_id=batch_id)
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
        res = orchestrator.run_stage_agent(
            iterations=iterations,
            single_alert_id=single_alert,
            only_pending=True,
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
        res = orchestrator.run_end_to_end(custom_batch_id=custom_batch, iterations=iterations)
        return JSONResponse(content=res)
    except Exception as e:
        logger.error(f"End-to-end execution error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8080)
