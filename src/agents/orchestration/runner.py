"""
src/agents/orchestration/runner.py
Batch Runner for Card Risk Investigation Agent.
Executes the mandatory Week 2-3 acceptance milestone:
- Loops over all 12 alerts from card_gold.alerts.
- Runs each alert 3 times to verify deterministic stability.
- Enforces citation verification against BigQuery.
- Persists all execution steps into BigQuery table card_gold.agent_runs.
"""

import os
import sys
import json
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any
from uuid import uuid4
from google.cloud import bigquery

from src.warehouse.bq_client import get_bq_client
from src.agents.investigator import ADKRiskInvestigationAgent
from src.agents.schemas import InvestigationDossier
from src.agents.validation import CitationVerifier
from src.agents.investigator.metrics import InvestigationMetrics

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("card_risk.agents.runner")

# Standard IST timezone representation (UTC+5:30)
IST = timezone(timedelta(hours=5, minutes=30))


# Cached guard to avoid redundant DDL queries on BigQuery
_AGENT_RUNS_TABLE_INITIALIZED = False


def ensure_agent_runs_table():
    """Creates the card_gold.agent_runs BigQuery audit table if it doesn't already exist."""
    global _AGENT_RUNS_TABLE_INITIALIZED
    if _AGENT_RUNS_TABLE_INITIALIZED:
        return

    client = get_bq_client()
    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    ddl = f"""
    CREATE TABLE IF NOT EXISTS `{table_id}` (
      alert_id STRING NOT NULL OPTIONS(description = 'The investigated alert tracking ID (ALT-YYYYMM-XXX)'),
      run_number INT64 NOT NULL OPTIONS(description = 'Iteration index of the investigation (1, 2, or 3)'),
      run_time TIMESTAMP NOT NULL OPTIONS(description = 'Execution timestamp in IST (Asia/Kolkata)'),
      recommendation STRING NOT NULL OPTIONS(description = 'ESCALATE, CLEAR, VERIFY, or FAILED when no dossier was produced'),
      confidence STRING NOT NULL OPTIONS(description = 'HIGH, MEDIUM, LOW, or UNAVAILABLE for failed runs'),
      tool_calls JSON OPTIONS(description = 'Step-by-step trace of tool names, arguments, and returned results'),
      output_json JSON NOT NULL OPTIONS(description = 'Validated dossier, or JSON null for failed runs'),
      batch_id STRING OPTIONS(description = 'Unified batch identifier'),
      run_id STRING,
      run_status STRING,
      duration_ms FLOAT64,
      execution_metrics JSON
    )
    PARTITION BY DATE(run_time)
    CLUSTER BY alert_id;
    """
    if client.client:
        client.client.query(ddl).result()
    else:
        client.execute_query(ddl)
    migration = f"""
    ALTER TABLE `{table_id}`
      ADD COLUMN IF NOT EXISTS batch_id STRING,
      ADD COLUMN IF NOT EXISTS run_id STRING,
      ADD COLUMN IF NOT EXISTS run_status STRING,
      ADD COLUMN IF NOT EXISTS duration_ms FLOAT64,
      ADD COLUMN IF NOT EXISTS execution_metrics JSON
    """
    if client.client:
        client.client.query(migration).result()
    else:
        client.execute_query(migration)
    _AGENT_RUNS_TABLE_INITIALIZED = True
    logger.info(f"Verified BigQuery table: {table_id}")


def _next_run_number(alert_id: str, fallback_run_number: int | None = None) -> int:
    """Returns the next sequential run number for an alert, persisting history across batches."""
    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    query = f"""
    SELECT COALESCE(MAX(run_number), 0) + 1 AS next_run_number
    FROM `{table_id}`
    WHERE alert_id = @alert_id
    """
    try:
        rows = get_bq_client().execute_query(
            query,
            parameters=[bigquery.ScalarQueryParameter("alert_id", "STRING", alert_id)],
        )
        if rows:
            return int(rows[0].get("next_run_number") or 1)
    except Exception:
        logger.warning("Could not resolve next run number for %s; using fallback %s", alert_id, fallback_run_number or 1)
    return int(fallback_run_number or 1)


def persist_agent_run(
    alert_id: str,
    run_number: int,
    dossier: InvestigationDossier | None,
    tool_calls: List[Dict[str, Any]],
    batch_id: str = None,
    execution_metrics: InvestigationMetrics | None = None,
):
    """Appends an agent investigation run into card_gold.agent_runs."""
    client = get_bq_client()
    table_id = os.environ.get("AGENT_RUNS_TABLE", "card_gold.agent_runs")
    resolved_run_number = _next_run_number(alert_id, fallback_run_number=run_number)
    now_ist = datetime.now(IST)

    query = f"""
    INSERT INTO `{table_id}` (
      alert_id,
      run_number,
      run_time,
      recommendation,
      confidence,
      tool_calls,
      output_json,
      batch_id,
      run_id,
      run_status,
      duration_ms,
      execution_metrics
    ) VALUES (
      @alert_id,
      @run_number,
      @run_time,
      @recommendation,
      @confidence,
      PARSE_JSON(@tool_calls),
      PARSE_JSON(@output_json),
      @batch_id,
      @run_id,
      @run_status,
      @duration_ms,
      PARSE_JSON(@execution_metrics)
    )
    """
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("alert_id", "STRING", alert_id),
            bigquery.ScalarQueryParameter("run_number", "INT64", resolved_run_number),
            bigquery.ScalarQueryParameter("run_time", "TIMESTAMP", now_ist),
            bigquery.ScalarQueryParameter("recommendation", "STRING", dossier.recommendation if dossier else "FAILED"),
            bigquery.ScalarQueryParameter("confidence", "STRING", dossier.confidence if dossier else "UNAVAILABLE"),
            bigquery.ScalarQueryParameter("tool_calls", "STRING", json.dumps(tool_calls)),
            bigquery.ScalarQueryParameter("output_json", "STRING", dossier.model_dump_json() if dossier else "null"),
            bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id or "AGENT_RUN"),
            bigquery.ScalarQueryParameter("run_id", "STRING", execution_metrics.run_id if execution_metrics else str(uuid4())),
            bigquery.ScalarQueryParameter("run_status", "STRING", execution_metrics.status if execution_metrics else "completed"),
            bigquery.ScalarQueryParameter("duration_ms", "FLOAT64", execution_metrics.duration_ms if execution_metrics else None),
            bigquery.ScalarQueryParameter(
                "execution_metrics", "STRING",
                json.dumps(execution_metrics.to_dict()) if execution_metrics else "null",
            ),
        ]
    )
    if client.client:
        client.client.query(query, job_config=job_config).result()
    else:
        client.execute_query(query, parameters=job_config.query_parameters)


def fetch_all_alerts() -> List[str]:
    """Fetches list of all 12 alert_ids from card_gold.alerts."""
    client = get_bq_client()
    query = "SELECT alert_id FROM `card_gold.alerts` ORDER BY alert_id ASC"
    rows = client.execute_query(query)
    return [r["alert_id"] for r in rows]


def _verify_dossier_confidence(
    verifier: CitationVerifier,
    dossier: InvestigationDossier,
    alert_id: str,
    log_cb: Any = None,
) -> None:
    valid_citations, citation_errs = verifier.verify_dossier_citations(dossier)
    limitations = []
    if not dossier.evidence:
        limitations.append("No evidence was cited.")
    if not valid_citations:
        limitations.append(f"Citation verification failed: {'; '.join(citation_errs)}")
    if limitations:
        dossier.confidence = "LOW"
        dossier.confidence_reason = f"{dossier.confidence_reason} {' '.join(limitations)}"
        message = f"Confidence for {alert_id} reduced to LOW: {' '.join(limitations)}"
        logger.warning(message)
        if log_cb:
            log_cb(f"  [GUARD] {message}")


def _investigate_and_persist(
    agent: ADKRiskInvestigationAgent, verifier: CitationVerifier,
    alert_id: str, run_number: int, log_cb: Any, batch_id: str,
) -> InvestigationDossier:
    metrics = InvestigationMetrics()
    try:
        dossier, tool_calls = agent.investigate(
            alert_id, log_cb=log_cb, execution_metrics=metrics,
        )
        _verify_dossier_confidence(verifier, dossier, alert_id, log_cb)
    except BaseException as error:
        metrics.finish("cancelled" if metrics.status == "cancelled" else "failed", error)
        try:
            persist_agent_run(
                alert_id, run_number, None, metrics.tool_calls,
                batch_id=batch_id, execution_metrics=metrics,
            )
        except Exception:
            logger.exception("Could not persist failed investigation metrics for %s", alert_id)
        raise
    metrics.finish(metrics.status if metrics.status != "running" else "completed")
    persist_agent_run(
        alert_id, run_number, dossier, tool_calls,
        batch_id=batch_id, execution_metrics=metrics,
    )
    return dossier


def run_batch_investigations(iterations: int = 1, single_alert_id: str = None, log_cb: Any = None , batch_id:str = None):
    """
    Executes investigations across specified iterations.
    If single_alert_id is provided, only investigates that alert.
    Validates deterministic consistency across runs.
    """
    ensure_agent_runs_table()
    resolved_batch_id = batch_id or f"AGENT_{uuid4()}"
    if single_alert_id:
        alerts = [single_alert_id.strip()]
        logger.info(f"Targeting single alert: {single_alert_id}")
    else:
        alerts = fetch_all_alerts()
    if not alerts:
        logger.warning("No alerts found to investigate!")
        return

    logger.info(f"Loaded {len(alerts)} alerts to investigate across {iterations} iterations.")
    if log_cb:
        log_cb(f"Initiating investigation batch: {len(alerts)} alert(s) across {iterations} iteration(s)...")

    agent = ADKRiskInvestigationAgent()
    verifier = CitationVerifier()
    run_history: Dict[str, List[str]] = {aid: [] for aid in alerts}

    # Parallel concurrency configuration (bounded to prevent rate limits)
    max_workers_cfg = int(os.environ.get("AGENT_MAX_WORKERS", 1))

    for run_idx in range(1, iterations + 1):
        iter_msg = f"=== ITERATION {run_idx}/{iterations} ==="
        logger.info(iter_msg)
        if log_cb and iterations > 1:
            log_cb(iter_msg)

        if len(alerts) > 1 and max_workers_cfg > 1:
            # Parallel execution for batch investigations
            from concurrent.futures import ThreadPoolExecutor, as_completed
            workers = min(max_workers_cfg, len(alerts))
            logger.info(f"Running iteration {run_idx} with {workers} concurrent workers.")

            def _investigate_worker(aid: str):
                local_agent = ADKRiskInvestigationAgent()
                dossier = _investigate_and_persist(local_agent, verifier, aid, run_idx, log_cb , resolved_batch_id)
                return aid, dossier.recommendation, dossier.confidence

            with ThreadPoolExecutor(max_workers=workers) as executor:
                future_to_aid = {executor.submit(_investigate_worker, aid): aid for aid in alerts}
                batch_results = {}
                for future in as_completed(future_to_aid):
                    aid = future_to_aid[future]
                    try:
                        res_aid, rec, conf = future.result()
                        batch_results[res_aid] = rec
                        logger.info(f"Result for {res_aid}: {rec} (Confidence: {conf})")
                    except Exception as exc:
                        logger.error(f"Worker failed on alert {aid}: {exc}")
                        batch_results[aid] = "FAILED"

            # Maintain deterministic ordering in run_history
            for aid in alerts:
                rec_val = batch_results.get(aid, "FAILED")
                run_history[aid].append(rec_val)
        else:
            # Sequential execution fallback
            for alert_id in alerts:
                dossier = _investigate_and_persist(agent, verifier, alert_id, run_idx, log_cb , resolved_batch_id)
                run_history[alert_id].append(dossier.recommendation)
                logger.info(f"Result for {alert_id}: {dossier.recommendation} (Confidence: {dossier.confidence})")

    # Verify Acceptance Milestone: Outcome consistency across all runs
    logger.info("\n=================== DETERMINISTIC CONSISTENCY REPORT ===================")
    all_consistent = True
    for alert_id, outcomes in run_history.items():
        is_consistent = len(set(outcomes)) == 1 and "FAILED" not in outcomes
        status = "PASSED (Identical)" if is_consistent else "FAILED (Inconsistent)"
        logger.info(f"Alert {alert_id}: Outcomes = {outcomes} -> {status}")
        if not is_consistent:
            all_consistent = False

    logger.info(f"Overall Consistency Invariant: {'PASSED' if all_consistent else 'FAILED'}")
    if any("FAILED" in outcomes for outcomes in run_history.values()):
        raise RuntimeError("One or more investigations failed; see Admin Panel execution metrics.")


if __name__ == "__main__":
    run_batch_investigations(iterations=1)
