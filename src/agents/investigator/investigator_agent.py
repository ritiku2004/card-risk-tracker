"""
src/agents/investigator/investigator_agent.py
Official Google ADK (google-adk) Card Risk Investigation Agent.
Uses official google.adk.Agent, google.adk.runners.Runner, and google.adk.sessions.InMemorySessionService.
Follows Google ADK open-source architecture standards and Card_Risk_Requirement_Doc_2.pdf.
"""

import os
import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import aclosing
from time import perf_counter
from typing import Dict, Any, List, Tuple
from uuid import uuid4
from google.adk import Agent
from google.adk.models import Gemini
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from src.agents.prompts import SYSTEM_INSTRUCTION
from src.agents.schemas import InvestigationDossier
from src.agents.tools import ALL_TOOLS
from src.core.retry_policy import is_retryable_error
from .metrics import (
    InvestigationMetrics, active_metrics, before_model, after_model, model_error,
    before_tool, after_tool, tool_error, tool_response_failed,
)

logger = logging.getLogger("card_risk.agents.investigator")

try:
    import yaml
    YAML_AVAILABLE = True
except ImportError:
    YAML_AVAILABLE = False


def _tool_response_failed(response: Any) -> bool:
    """Recognize tool errors, including ADK-wrapped list results."""
    return tool_response_failed(response)


def load_agent_config(config_path: str = "config/agent_config.yaml") -> Dict[str, Any]:
    """Loads agent parameters from external YAML configuration with graceful fallback."""
    if os.path.exists(config_path) and YAML_AVAILABLE:
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        except Exception as e:
            logger.warning(f"Failed to parse {config_path}: {e}. Using default configuration.")
    elif os.path.exists(config_path) and not YAML_AVAILABLE:
        logger.info(f"PyYAML not installed in current environment. Using production defaults.")
    return {}


class ADKRiskInvestigationAgent:
    """
    Official Google ADK Risk Investigation Agent.
    Coordinates Gemini 2.5 Flash function-calling over BigQuery read-only tools
    via the official `google.adk` framework runtime.
    """

    def __init__(self, config_path: str = "config/agent_config.yaml"):
        cfg = load_agent_config(config_path)
        agent_cfg = cfg.get("agent", {})

        self.name = agent_cfg.get("name", "card_risk_investigator")
        self.app_name = agent_cfg.get("app_name", "card_risk_tracker")
        self.model_name = agent_cfg.get("model", "gemini-2.5-flash")
        self.temperature = float(agent_cfg.get("temperature", 0.0))
        self.seed = int(agent_cfg.get("seed", 42))
        self.max_tool_steps = agent_cfg.get("max_tool_steps", 12)

        # 1. Initialize the official Google ADK Agent with deterministic sampling
        gen_cfg = types.GenerateContentConfig(
            temperature=self.temperature,
            seed=self.seed,
            max_output_tokens=agent_cfg.get("max_output_tokens"),
        )
        self.agent = Agent(
            name=self.name,
            model=self.model_name,
            instruction=SYSTEM_INSTRUCTION,
            tools=ALL_TOOLS,
            generate_content_config=gen_cfg,
            output_schema=InvestigationDossier,
            before_model_callback=before_model,
            after_model_callback=after_model,
            on_model_error_callback=model_error,
            before_tool_callback=before_tool,
            after_tool_callback=after_tool,
            on_tool_error_callback=tool_error,
        )

        # 2. Initialize ADK Session Service and Runner
        self.session_service = InMemorySessionService()
        self.runner = Runner(
            app_name=self.app_name,
            agent=self.agent,
            session_service=self.session_service,
            auto_create_session=True,
        )

    def investigate(
        self, alert_id: str, log_cb: Any = None, execution_metrics: InvestigationMetrics | None = None,
    ) -> Tuple[InvestigationDossier, List[Dict[str, Any]]]:
        """Run an investigation synchronously with loop-scoped client cleanup."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self._investigate_with_cleanup(alert_id, log_cb, execution_metrics))

        # Keep the synchronous API usable by callers already running an event loop  .
        with ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(
                lambda: asyncio.run(self._investigate_with_cleanup(alert_id, log_cb, execution_metrics))
            ).result()

    async def _investigate_with_cleanup(
        self, alert_id: str, log_cb: Any = None, execution_metrics: InvestigationMetrics | None = None,
    ) -> Tuple[InvestigationDossier, List[Dict[str, Any]]]:
        metrics = execution_metrics if execution_metrics is not None else InvestigationMetrics()
        metrics.model_name = self.model_name
        token = active_metrics.set(metrics)
        agent_start = perf_counter()
        try:
            model = Gemini(model=self.model_name)
            self.agent.model = model
            with model.api_client as client:
                async with client.aio:
                    try:
                        result = await self._investigate_async(alert_id, log_cb)
                    finally:
                        await self.runner.close()
            if metrics.status == "running":
                metrics.status = "completed"
            return result
        except BaseException as error:
            metrics.finish("cancelled" if isinstance(error, asyncio.CancelledError) else "failed", error)
            raise
        finally:
            metrics.agent_duration_ms = round((perf_counter() - agent_start) * 1000, 3)
            if execution_metrics is None:
                metrics.finish(metrics.status)
            active_metrics.reset(token)

    async def _investigate_async(
        self, alert_id: str, log_cb: Any = None,
    ) -> Tuple[InvestigationDossier, List[Dict[str, Any]]]:
        """
        Runs an end-to-end investigation for a single alert_id using the official Google ADK Runner.
        Captures every intermediate function call and function response Event for BigQuery audit logging.

        Args:
            alert_id: The alert identifier (e.g. 'ALT-202609-001').
            log_cb: Optional callback to stream live progress logs to the Workbench UI.

        Returns:
            Tuple of (InvestigationDossier, list of tool_calls history).
        """
        msg_start = f"Starting AI Risk investigation for alert: {alert_id} (Model: {self.model_name})"
        logger.info(msg_start)
        if log_cb:
            log_cb(f"  [AGENT] {msg_start}")

        metrics = active_metrics.get()
        if metrics is None:
            raise RuntimeError("Investigation metrics context is not initialized.")
        tool_calls_history = metrics.tool_calls
        failed_tools: set[str] = set()
        final_text = ""

        # Optimization: Pre-fetch alert details if available to reduce 1 full LLM roundtrip
        from src.agents.tools.alert_tools import get_alert
        from src.agents.prompts.playbooks import dynamic_playbook_registry

        alert_info = {}
        prefetch_id = str(uuid4())
        metrics.start_tool(prefetch_id, "get_alert", {"alert_id": alert_id}, source="prefetch")
        try:
            alert_info = get_alert(alert_id) or {}
        except Exception as e:
            metrics.end_tool(prefetch_id, error=e)
            logger.warning(f"Initial get_alert lookup failed for {alert_id}: {e}")
            failed_tools.add("get_alert")
        else:
            metrics.end_tool(prefetch_id, result=alert_info)
        if _tool_response_failed(alert_info):
            logger.warning(f"Initial get_alert lookup returned an error for {alert_id}: {alert_info}")
            failed_tools.add("get_alert")

        cid = alert_info.get("customer_id")
        rid = alert_info.get("rule_id")
        adate = alert_info.get("alert_date")
        t_ids = alert_info.get("triggering_ids")
        obs_val = alert_info.get("observed_value")
        thresh_val = alert_info.get("threshold_value")

        active_playbook = dynamic_playbook_registry.get_playbook(rid or "ALL")

        pk_instructions = (
            "\n=== MANDATORY CITATION PRIMARY KEYS ===\n"
            "Every item in evidence[] MUST cite real records where record_id matches the table PK:\n"
            "- card_silver.card_transactions -> txn_id (e.g. 'TXN_...')\n"
            "- card_silver.customers         -> customer_id (e.g. 'C_...')\n"
            "- card_silver.merchants         -> merchant_id (e.g. 'M_...')\n"
            "- card_silver.account_events    -> event_id (e.g. 'EVT_...')\n"
            "- card_silver.card_repayments   -> repayment_id (e.g. 'REP_...')\n"
            "- card_silver.disputes          -> dispute_id (e.g. 'DSP_...')\n"
            "- card_silver.notes             -> note_id (e.g. 'NOTE_...')\n"
            "- card_gold.alerts              -> alert_id (e.g. 'ALT-...')\n"
        )

        if cid and rid and not alert_info.get("error"):
            prompt_text = (
                f"You are investigating alert_id '{alert_id}'.\n"
                f"Initial Alert Facts (from card_gold.alerts):\n"
                f"- Customer ID: {cid}\n"
                f"- Rule Breached: {rid}\n"
                f"- Alert Date: {adate}\n"
                f"- Observed Value: {obs_val} (Threshold: {thresh_val})\n"
                f"- Triggering IDs: {t_ids}\n\n"
                "Use these prefetched facts. Do not call get_alert again unless a required alert detail is missing.\n\n"
                f"=== ACTIVE DYNAMIC PLAYBOOK ({rid}) ===\n"
                f"{active_playbook}\n"
                f"{pk_instructions}\n"
                f"=== HIGH-SPEED PROTOCOL (PARALLEL RETRIEVAL) ===\n"
                f"In your first turn, emit parallel calls simultaneously for:\n"
                f"1. get_customer('{cid}') and get_transactions('{cid}')\n"
                f"2. The mandatory lead for {rid} (Lead B get_account_events for R1, Lead C get_common_point for R2, Lead A get_merchant for R3, Lead D get_repayments for R4)\n"
                f"3. get_notes('{cid}')\n\n"
                f"In Turn 2, apply the playbook: ESCALATE (if any red flag exists), CLEAR (if verified legitimate proof in records), or VERIFY.\n"
                f"Output ONLY the final JSON conforming to InvestigationDossier schema with 100% cited evidence."
            )
        else:
            prompt_text = (
                f"You are investigating alert_id '{alert_id}'.\n"
                "The prefetch did not supply the required alert facts.\n"
                f"{pk_instructions}\n"
                f"Execution Steps:\n"
                f"1. Call get_alert('{alert_id}') to discover customer_id, rule_id (R1/R2/R3/R4), breach date, and triggering IDs.\n"
                f"2. Call get_customer(customer_id) and get_transactions(customer_id).\n"
                f"3. Follow the specific mandatory lead for this rule:\n"
                f"   - If R1 (Spend Spike): Lead B get_account_events, Lead A get_merchant, get_notes.\n"
                f"   - If R2 (Two Cities): Lead C get_common_point, travel transactions, get_notes.\n"
                f"   - If R3 (Repeat Disputes): Lead A get_merchant, Lead B get_account_events, past disputes, get_notes.\n"
                f"   - If R4 (Overpayment): Lead D get_repayments (who paid, cash vs transfer), get_notes.\n"
                f"4. Apply the rule playbook to determine recommendation: ESCALATE (any red flag), CLEAR (legitimate proof in records), or VERIFY.\n"
                f"5. Output ONLY the final JSON object conforming to the InvestigationDossier schema with 100% cited evidence."
            )

        new_message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt_text)]
        )

        # Execute using official ADK Runner event stream with exponential backoff on transient errors
        max_investigation_retries = 3
        dossier = None
        for attempt in range(1, max_investigation_retries + 1):
            metrics.attempt = attempt
            final_text = ""
            failed_tools = set()
            try:
                step = 0
                async with aclosing(self.runner.run_async(
                    user_id="risk_analyst",
                    session_id=f"session_{alert_id}_attempt_{attempt}",
                    new_message=new_message,
                )) as events:
                    async for event in events:
                        # 1. Capture Function Calls (Tool invocations)
                        f_calls = event.get_function_calls()
                        if f_calls:
                            step += 1
                            if step > self.max_tool_steps:
                                metrics.status = "incomplete"
                                cb_msg = f"Circuit breaker triggered: Exceeded max_tool_steps ({self.max_tool_steps}) on {alert_id}. Halting tool execution."
                                logger.warning(cb_msg)
                                if log_cb:
                                    log_cb(f"  [CIRCUIT_BREAKER] {cb_msg}")
                                break

                            for fc in f_calls:
                                tool_name = fc.name
                                tool_args = dict(fc.args) if fc.args else {}
                                metrics.request_tool(
                                    getattr(fc, "id", None) or str(uuid4()),
                                    tool_name, tool_args, step=step,
                                )
                                log_msg = f"  -> Step {step}: Called tool '{tool_name}' with args {tool_args}"
                                logger.info(log_msg)
                                if log_cb:
                                    log_cb(f"  [TOOL] {log_msg}")

                        # 2. Capture Function Responses (Tool results returned to Gemini)
                        f_resps = event.get_function_responses()
                        for fr in f_resps or []:
                            if _tool_response_failed(fr.response):
                                failed_tools.add(fr.name)
                                logger.warning(f"Tool '{fr.name}' returned an error for {alert_id}: {fr.response}")
                        for fr in f_resps or []:
                            if getattr(fr, "id", None):
                                metrics.tool_response(fr.id, fr.response)

                        # 3. Capture Final LLM Response Text
                        if event.is_final_response():
                            if event.message and event.message.parts:
                                for part in event.message.parts:
                                    if hasattr(part, "text") and part.text:
                                        final_text += part.text

            except Exception as e:
                metrics.attempt_failed(e)
                if not is_retryable_error(e):
                    error_msg = f"Non-retryable investigation error on {alert_id}; not restarting: {e}"
                    logger.error(error_msg)
                    if log_cb:
                        log_cb(f"  [ERROR] {error_msg}")
                    raise
                logger.warning(f"Transient error running investigation on {alert_id} (attempt {attempt}/{max_investigation_retries}): {e}")
                if attempt == max_investigation_retries:
                    logger.error(f"Failed all {max_investigation_retries} attempts investigating alert {alert_id}: {e}")
                    raise
                await asyncio.sleep(2 ** attempt)
                continue

            try:
                dossier = self._parse_json_response(final_text, alert_id, strict=True)
            except ValueError as e:
                malformed_msg = f"Malformed or invalid dossier JSON for alert {alert_id} (attempt {attempt}/{max_investigation_retries}): {e}"
                logger.warning(malformed_msg)
                if log_cb:
                    log_cb(f"  [FORMAT_RETRY] {malformed_msg}")

                if attempt == max_investigation_retries:
                    dossier = self._parse_json_response(final_text, alert_id)
                    break

                await asyncio.sleep(2 ** attempt)
                continue

            break

        if dossier is None:
            raise RuntimeError(f"Investigation failed to produce a dossier for alert {alert_id}")

        if failed_tools:
            confidence_cap = "MEDIUM" if len(failed_tools) == 1 else "LOW"
            confidence_rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}
            if confidence_rank[dossier.confidence] > confidence_rank[confidence_cap]:
                dossier.confidence = confidence_cap
            dossier.confidence_reason = (
                f"{dossier.confidence_reason} "
                f"Tool failure cap: {confidence_cap}; {len(failed_tools)} distinct tool(s) failed: "
                f"{', '.join(sorted(failed_tools))}."
            )
            confidence_msg = f"Confidence for {alert_id}: {dossier.confidence}. {dossier.confidence_reason}"
            logger.warning(confidence_msg)
            if log_cb:
                log_cb(f"  [GUARD] {confidence_msg}")

        # Deterministic Safety Invariant: Never CLEAR if red flags exist!
        if dossier.red_flags and dossier.recommendation == "CLEAR":
            warn_msg = f"Safety Invariant Override on {alert_id}: red_flags present with CLEAR. Overridden to ESCALATE."
            logger.warning(warn_msg)
            if log_cb:
                log_cb(f"  [GUARD] {warn_msg}")
            dossier.recommendation = "ESCALATE"
            dossier.confidence = "LOW"
            dossier.confidence_reason += " Recommendation changed by the red-flag safety guard; review required."

        res_msg = f"Investigation completed for {alert_id}: {dossier.recommendation} (Pre-verification confidence: {dossier.confidence}) | Cited {len(dossier.evidence)} fact(s)"
        logger.info(res_msg)
        if log_cb:
            log_cb(f"  [VERDICT] {res_msg}")

        return dossier, tool_calls_history

    def _parse_json_response(
        self,
        text: str,
        alert_id: str = "UNKNOWN_ALERT",
        strict: bool = False,
    ) -> InvestigationDossier:
        """Extract, validate, and optionally strictly retry a model dossier."""
        import re

        clean_text = text.strip()
        candidates: list[str] = []

        if strict and not clean_text:
            raise ValueError("Model returned an empty final response")

        json_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean_text)
        if json_match:
            candidates.append(json_match.group(1).strip())

        brace_match = re.search(r"(\{[\s\S]*\})", clean_text)
        if brace_match:
            candidates.append(brace_match.group(1).strip())

        candidates.append(clean_text)

        parse_errors: list[str] = []
        for candidate in candidates:
            if not candidate:
                continue
            try:
                data = json.loads(candidate)
            except json.JSONDecodeError as e:
                parse_errors.append(str(e))
                continue

            try:
                dossier = InvestigationDossier(**data)
            except Exception as e:
                parse_errors.append(f"schema validation failed: {e}")
                if strict:
                    continue
                logger.error(f"Pydantic validation failed for alert {alert_id}: {e}\nParsed dict: {data}")
                return InvestigationDossier(
                    alert_id=alert_id,
                    evidence=[],
                    recommendation=data.get("recommendation", "ESCALATE"),
                    red_flags=data.get("red_flags", [str(e)]),
                    summary=data.get("analyst_summary") or data.get("explanation") or str(data),
                    customer_questions=data.get("customer_questions", []),
                    leads_followed=data.get("leads_followed", []),
                    confidence="LOW",
                    confidence_reason="Schema validation failed; fallback discarded the original evidence.",
                )

            if dossier.alert_id != alert_id:
                error = f"Dossier alert_id '{dossier.alert_id}' does not match requested '{alert_id}'"
                if strict:
                    raise ValueError(error)
                logger.error(error)

            if dossier.recommendation == "CLEAR" and dossier.red_flags:
                error = "CLEAR recommendation conflicts with non-empty red_flags"
                if strict:
                    raise ValueError(error)
                logger.error(error)

            return dossier

        detail = parse_errors[-1] if parse_errors else "no JSON object found"
        if strict:
            raise ValueError(detail)

        logger.error(f"JSON Parsing failed for alert {alert_id}: {detail}\nRaw text: {text}")
        return InvestigationDossier(
            alert_id=alert_id,
            evidence=[],
            recommendation="ESCALATE",
            red_flags=[f"Model response formatting error: {detail}"],
            summary=["Investigation completed with parsing exception.", "Flagged for manual review."],
            customer_questions=[],
            leads_followed=[],
            confidence="LOW",
            confidence_reason="JSON parsing fallback",
        )
