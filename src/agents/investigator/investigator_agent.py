"""
src/agents/investigator/investigator_agent.py
Official Google ADK (google-adk) Card Risk Investigation Agent.
Uses official google.adk.Agent, google.adk.runners.Runner, and google.adk.sessions.InMemorySessionService.
Follows Google ADK open-source architecture standards and Card_Risk_Requirement_Doc_2.pdf.
"""

import os
import json
import logging
import yaml
from typing import Dict, Any, List, Tuple
from google.adk import Agent
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from src.agents.prompts import SYSTEM_INSTRUCTION
from src.agents.schemas import InvestigationDossier
from src.agents.tools import ALL_TOOLS

logger = logging.getLogger("card_risk.agents.investigator")


def load_agent_config(config_path: str = "config/agent_config.yaml") -> Dict[str, Any]:
    """Loads agent parameters from external YAML configuration."""
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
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
        self.max_tool_steps = agent_cfg.get("max_tool_steps", 12)

        # 1. Initialize the official Google ADK Agent
        self.agent = Agent(
            name=self.name,
            model=self.model_name,
            instruction=SYSTEM_INSTRUCTION,
            tools=ALL_TOOLS,
        )

        # 2. Initialize ADK Session Service and Runner
        self.session_service = InMemorySessionService()
        self.runner = Runner(
            app_name=self.app_name,
            agent=self.agent,
            session_service=self.session_service,
            auto_create_session=True,
        )

    def investigate(self, alert_id: str) -> Tuple[InvestigationDossier, List[Dict[str, Any]]]:
        """
        Runs an end-to-end investigation for a single alert_id using the official Google ADK Runner.
        Captures every intermediate function call and function response Event for BigQuery audit logging.

        Args:
            alert_id: The alert identifier (e.g. 'ALT-202609-001').

        Returns:
            Tuple of (InvestigationDossier, list of tool_calls history).
        """
        logger.info(f"Starting Google ADK Runner investigation for alert: {alert_id}")

        tool_calls_history: List[Dict[str, Any]] = []
        final_text = ""

        prompt_text = (
            f"Please investigate alert_id '{alert_id}'. "
            f"Follow Step 1 (get_alert), customer and transaction basics, followed by relevant leads (A, B, C, D) and notes. "
            f"Apply the corresponding rule playbook and produce the final JSON according to the schema."
        )

        new_message = types.Content(
            role="user",
            parts=[types.Part.from_text(text=prompt_text)]
        )

        # Execute using official ADK Runner event stream
        step = 0
        events = self.runner.run(
            user_id="risk_analyst",
            session_id=f"session_{alert_id}",
            new_message=new_message,
        )

        for event in events:
            # 1. Capture Function Calls (Tool invocations)
            f_calls = event.get_function_calls()
            if f_calls:
                step += 1
                for fc in f_calls:
                    tool_calls_history.append({
                        "step": step,
                        "tool": fc.name,
                        "input": dict(fc.args) if fc.args else {},
                    })

            # 2. Capture Function Responses (Tool results returned to Gemini)
            f_resps = event.get_function_responses()
            if f_resps and tool_calls_history:
                for idx, fr in enumerate(f_resps):
                    target_idx = len(tool_calls_history) - len(f_resps) + idx
                    if 0 <= target_idx < len(tool_calls_history):
                        tool_calls_history[target_idx]["output"] = fr.response

            # 3. Capture Final LLM Response Text
            if event.is_final_response():
                if event.message and event.message.parts:
                    for part in event.message.parts:
                        if hasattr(part, "text") and part.text:
                            final_text += part.text

        # Parse and validate model final response into InvestigationDossier
        dossier = self._parse_json_response(final_text, alert_id)

        # Deterministic Safety Invariant: Never CLEAR if red flags exist!
        if dossier.red_flags and dossier.recommendation == "CLEAR":
            logger.warning(f"Safety Invariant Violation on {alert_id}: red_flags present with CLEAR. Overriding to ESCALATE.")
            dossier.recommendation = "ESCALATE"

        return dossier, tool_calls_history

    def _parse_json_response(self, text: str, alert_id: str) -> InvestigationDossier:
        """Extracts JSON substring and validates against Pydantic schema."""
        clean_text = text.strip()
        if clean_text.startswith("```json"):
            clean_text = clean_text[7:]
        if clean_text.startswith("```"):
            clean_text = clean_text[3:]
        if clean_text.endswith("```"):
            clean_text = clean_text[:-3]
        clean_text = clean_text.strip()

        try:
            data = json.loads(clean_text)
            return InvestigationDossier(**data)
        except Exception as e:
            logger.error(f"JSON Parsing failed for alert {alert_id}: {e}\nRaw text: {text}")
            return InvestigationDossier(
                alert_id=alert_id,
                evidence=[],
                recommendation="ESCALATE",
                red_flags=[f"Model response formatting error: {str(e)}"],
                summary="Investigation completed with parsing exception. Flagged for manual review.",
                customer_questions=[],
                leads_followed=[],
                confidence="LOW",
                confidence_reason="JSON parsing fallback",
            )
