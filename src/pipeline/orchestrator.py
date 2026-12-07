"""
src/pipeline/orchestrator.py
Unified Orchestrator for Card Risk Tracker.
Executes individual stages (Bronze, Silver, Gold, Agent) or the complete end-to-end pipeline.
Provides logging hooks for live UI progress streaming.
"""

import logging
from typing import Dict, Any, Optional, Callable
from src.pipeline.bronze_service import BronzeIngestionService
from src.pipeline.silver_service import SilverProcessingService
from src.pipeline.gold_service import GoldAlertService
from src.pipeline.agent_service import AgentInvestigationService
from src.pipeline.watermark_service import WatermarkService

logger = logging.getLogger("card_risk.pipeline.orchestrator")


class PipelineOrchestrator:
    """End-to-End Orchestrator chaining Bronze -> Silver -> Gold -> Agent."""

    def __init__(self):
        self.watermark = WatermarkService()
        self.bronze = BronzeIngestionService()
        self.silver = SilverProcessingService()
        self.gold = GoldAlertService()
        self.agent = AgentInvestigationService()

    def run_stage_bronze(self, custom_batch_id: Optional[str] = None, log_cb: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """Runs Step 1: Bronze GCS Delta Ingestion."""
        if log_cb:
            log_cb("[STEP 1/4] Scanning GCS for new or modified data...")
        result = self.bronze.ingest_delta(custom_batch_id=custom_batch_id)
        if log_cb:
            log_cb(f"[STEP 1/4 RESULT] {result.get('message', 'Completed')}")
        return result

    def run_stage_silver(self, batch_id: Optional[str] = None, log_cb: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """Runs Step 2: Silver Cleaning, Normalization & BR-4 Quarantine."""
        if log_cb:
            log_cb(f"[STEP 2/4] Executing Silver processing for batch: {batch_id or 'latest'}...")
        result = self.silver.process_silver(batch_id=batch_id)
        if log_cb:
            log_cb(f"[STEP 2/4 RESULT] {result.get('message', 'Completed')}")
        return result

    def run_stage_gold(self, batch_id: Optional[str] = None, log_cb: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
        """Runs Step 3: Gold Marts & Rule Evaluation."""
        if log_cb:
            log_cb(f"[STEP 3/4] Rebuilding Gold analytical marts & evaluating rules...")
        result = self.gold.process_gold(batch_id=batch_id)
        if log_cb:
            log_cb(f"[STEP 3/4 RESULT] {result.get('message', 'Completed')}")
        return result

    def run_stage_agent(
        self,
        iterations: int = 1,
        single_alert_id: Optional[str] = None,
        only_pending: bool = True,
        log_cb: Optional[Callable[[str], None]] = None,
        batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Runs Step 4: AI Card Risk Investigation Agent."""
        if log_cb:
            log_cb(f"[STEP 4/4] Dispatching AI Risk Investigator (Gemini 3.5 Flash)...")
        result = self.agent.run_investigations(
            iterations=iterations,
            single_alert_id=single_alert_id,
            only_pending=only_pending,
            batch_id=batch_id,
            log_cb=log_cb,
        )
        if log_cb:
            log_cb(f"[STEP 4/4 RESULT] {result.get('message', 'Completed')}")
        return result

    def run_end_to_end(
        self,
        custom_batch_id: Optional[str] = None,
        iterations: int = 1,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Dict[str, Any]:
        """
        Executes Master Flow:
          GCS Delta -> Bronze -> Silver -> Gold -> AI Agent
        """
        if log_cb:
            log_cb("==================================================================")
            log_cb(" STARTING MASTER END-TO-END PIPELINE RUN")
            log_cb("==================================================================")

        # 1. Bronze Delta
        bronze_res = self.run_stage_bronze(custom_batch_id=custom_batch_id, log_cb=log_cb)
        active_batch_id = bronze_res.get("batch_id") or custom_batch_id or self.silver.resolve_latest_batch_id()

        # 2. Silver Processing
        silver_res = self.run_stage_silver(batch_id=active_batch_id, log_cb=log_cb)

        # 3. Gold Marts & Alerts
        gold_res = self.run_stage_gold(batch_id=active_batch_id, log_cb=log_cb)

        # 4. AI Agent Investigations on pending alerts
        agent_res = self.run_stage_agent(iterations=iterations, only_pending=True, batch_id=active_batch_id, log_cb=log_cb)

        if log_cb:
            log_cb("==================================================================")
            log_cb(f" MASTER PIPELINE COMPLETED FOR BATCH: {active_batch_id}")
            log_cb("==================================================================")

        return {
            "status": "SUCCESS",
            "batch_id": active_batch_id,
            "bronze": bronze_res,
            "silver": silver_res,
            "gold": gold_res,
            "agent": agent_res,
        }
