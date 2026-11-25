"""
src/pipeline/agent_service.py
AI Card Risk Investigation Agent Service.
Integrates Google ADK / Gemini 2.5 Flash runner with incremental alert filtering,
citation guard verification, and execution trace logging into card_gold.agent_runs.
"""

import os
import logging
from typing import Dict, Any, List, Optional
from uuid import uuid4
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client
from src.agents.orchestration.runner import run_batch_investigations, ensure_agent_runs_table

logger = logging.getLogger("card_risk.pipeline.agent")


class AgentInvestigationService:
    """Manages AI Risk Agent investigations on pending/uninvestigated alerts."""

    def __init__(self):
        self.bq = get_bq_client()

    def get_pending_alerts(self, limit: Optional[int] = None) -> List[str]:
        """
        Retrieves alert IDs that have not yet been investigated in card_gold.agent_runs.
        """
        ensure_agent_runs_table()
        query = """
        SELECT a.alert_id
        FROM `card_gold.alerts` a
        LEFT JOIN `card_gold.agent_runs` r
          ON a.alert_id = r.alert_id AND r.recommendation != 'FAILED'
        WHERE a.status = 'OPEN' AND r.alert_id IS NULL
        ORDER BY a.alert_id ASC
        """
        if limit:
            query += f" LIMIT {int(limit)}"

        try:
            rows = self.bq.execute_query(query)
            return [r["alert_id"] for r in rows]
        except Exception as e:
            logger.error(f"Failed to query pending alerts: {e}")
            return []

    def run_investigations(
        self,
        iterations: int = 1,
        single_alert_id: Optional[str] = None,
        only_pending: bool = True,
        log_cb: Optional[Any] = None,
        batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Executes investigations. If only_pending=True, restricts execution to alerts
        lacking completed runs in card_gold.agent_runs.
        """
        ensure_agent_runs_table()

        if single_alert_id:
            target_alerts = [single_alert_id.strip()]
        elif only_pending:
            target_alerts = self.get_pending_alerts()
        else:
            rows = self.bq.execute_query("SELECT alert_id FROM `card_gold.alerts` ORDER BY alert_id ASC")
            target_alerts = [r["alert_id"] for r in rows]

        if not target_alerts:
            if log_cb:
                log_cb("No uninvestigated alerts found in card_gold.alerts.")
            return {
                "status": "SKIPPED",
                "message": "No pending alerts found to investigate.",
                "investigated_count": 0,
                "alerts": [],
            }

        resolved_batch_id = batch_id or f"AGENT_{uuid4()}"
        logger.info(f"Triggering AI Agent investigation for {len(target_alerts)} alert(s)...")
        if log_cb:
            log_cb(f"Starting autonomous investigations for {len(target_alerts)} alert(s) using Gemini 2.5 Flash...")

        # Execute investigation loop
        for idx, alert_id in enumerate(target_alerts, 1):
            if log_cb:
                log_cb(f"[{idx}/{len(target_alerts)}] Investigating Alert: {alert_id} ...")
            run_batch_investigations(
                iterations=iterations,
                single_alert_id=alert_id,
                log_cb=log_cb,
                batch_id=resolved_batch_id,
            )
            # Update alert status in card_gold.alerts
            try:
                update_sql = "UPDATE `card_gold.alerts` SET status = 'INVESTIGATED' WHERE alert_id = @alert_id"
                params = [bigquery.ScalarQueryParameter("alert_id", "STRING", alert_id)]
                self.bq.execute_query(update_sql, parameters=params)
            except Exception as e:
                logger.warning(f"Could not update status for alert {alert_id}: {e}")

        # Retrieve investigation summary from card_gold.agent_runs
        table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
        summary_query = f"""
        SELECT 
          alert_id,
          recommendation,
          confidence,
          run_time,
          batch_id
        FROM `{table_id}`
        WHERE alert_id IN UNNEST(@alert_ids)
          AND batch_id = @batch_id
          AND recommendation != 'FAILED'
        QUALIFY ROW_NUMBER() OVER(PARTITION BY alert_id ORDER BY run_time DESC) = 1
        ORDER BY alert_id ASC
        """
        params = [
            bigquery.ArrayQueryParameter("alert_ids", "STRING", target_alerts),
            bigquery.ScalarQueryParameter("batch_id" , "STRING", resolved_batch_id),    
        ]
        dossier_rows = self.bq.execute_query(summary_query, parameters=params)
        if len(dossier_rows) != len(target_alerts):
            raise RuntimeError("Could not retrieve all results from the current investigation batch.")
        return {
            "status": "SUCCESS",
            "message": f"Successfully investigated {len(target_alerts)} alert(s).",
            "investigated_count": len(target_alerts),
            "batch_id":resolved_batch_id,
            "alerts": target_alerts,
            "dossiers": dossier_rows,
        }
