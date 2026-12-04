"""
src/chatbot/planner/planner.py
Execution & Investigation Planner for the Fraud Investigation Copilot.
Distinguishes Standalone vs Context-Aware flows and plans multi-step investigations,
reports, knowledge answers, clarifications, and dynamic data queries.
"""

import json
import logging
import re
from typing import Any, Dict, List, Literal, Optional
from google.genai import types as genai_types
from pydantic import BaseModel, Field

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.knowledge import (
    FraudKnowledgeBase,
    RuleIntelligenceRepository,
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
)

logger = logging.getLogger("card_risk.chatbot.planner")

IntentType = Literal[
    "AUTONOMOUS_INVESTIGATION",
    "REPORT_GENERATION",
    "KNOWLEDGE_EXPLANATION",
    "DATABASE_QUERY",
    "CLARIFICATION",
    "DIRECT_ANSWER",
]


class ExecutionPlan(BaseModel):
    intent: IntentType
    report_type: Optional[Literal["weekly", "executive", "customer", "sar"]] = None
    is_ambiguous: bool = False
    clarification_question: Optional[str] = None
    clarification_options: List[Dict[str, str]] = Field(default_factory=list)
    direct_response: Optional[str] = None
    steps: List[str] = Field(default_factory=list)
    matched_fraud_patterns: List[str] = Field(default_factory=list)
    matched_rule_id: Optional[str] = None
    reasoning: str = ""


PLANNER_SYSTEM_PROMPT = """You are the Planning Layer of an autonomous Fraud Investigation Copilot.
Classify the user's request into one intent:
- AUTONOMOUS_INVESTIGATION: Request to investigate an alert/case/customer, explain what is suspicious, summarize a case, or analyze fraud risk on a specific entity.
- REPORT_GENERATION: Request for weekly fraud report, executive report, customer report, or SAR notes.
- KNOWLEDGE_EXPLANATION: Request explaining a fraud pattern (e.g. Account Takeover, Card Testing), a rule, or copilot capabilities.
- CLARIFICATION: Ambiguous standalone query where entity type is genuinely unclear AND no UI context is present.
- DATABASE_QUERY: General analytical/SQL lookup against BigQuery tables.
- DIRECT_ANSWER: Greetings or general conversational help.

CRITICAL RULE: If Active Context already provides an Alert ID or Customer ID, NEVER return CLARIFICATION for references like "this alert", "this case", "this customer", or "what is suspicious here".

Return strict JSON:
{
  "intent": "...",
  "report_type": "weekly"|"executive"|"customer"|"sar"|null,
  "is_ambiguous": false,
  "clarification_question": null,
  "clarification_options": [],
  "direct_response": null,
  "reasoning": "..."
}"""


class ExecutionPlanner:
    """Plans execution steps for Copilot queries using Context, Fraud KB, and Rule Intelligence."""

    def __init__(
        self,
        fraud_kb: Optional[FraudKnowledgeBase] = None,
        rule_repo: Optional[RuleIntelligenceRepository] = None,
        genai_client: Any = None,
        model_name: str = "gemini-2.5-flash",
    ):
        self.fraud_kb = fraud_kb or get_fraud_knowledge_base()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()
        self.genai_client = genai_client
        self.model_name = model_name

    def plan(
        self,
        question: str,
        context: SharedInvestigationContext,
        conversation_history: str = "",
    ) -> ExecutionPlan:
        q = (question or "").strip()
        q_lower = q.lower()
        has_active_entity = bool(context.alert.alert_id or context.customer.customer_id)

        # 1. Reporting intents (SAR, weekly, executive, customer report)
        if any(
            kw in q_lower
            for kw in (
                "sar note",
                "sar notes",
                "suspicious activity report",
                "weekly fraud report",
                "weekly report",
                "executive report",
                "customer report",
                "fraud report",
            )
        ):
            rtype = self._detect_report_type(q_lower, has_active_entity)
            return ExecutionPlan(
                intent="REPORT_GENERATION",
                report_type=rtype,
                steps=[
                    f"Resolve scope for {rtype} report (mode={context.mode})",
                    "Query aggregated metrics and historical records via read-only BigQuery",
                    "Mask PII and compile structured report narrative",
                ],
                reasoning=f"Detected {rtype} report generation request.",
            )

        # 2. Autonomous Investigation intents
        investigation_triggers = (
            "investigate",
            "suspicious",
            "summarize this case",
            "summarize case",
            "explain this alert",
            "explain alert",
            "analyze this alert",
            "assess risk",
            "what happened here",
            "hypothes",
        )
        if any(t in q_lower for t in investigation_triggers) and (
            has_active_entity or re.search(r"\b(?:ALT[-_][A-Za-z0-9\-_]+|CUST[-_]?\d+|C_?\d{3,5})\b", q, re.IGNORECASE)
        ):
            rule_id = context.alert.rule_id
            patterns = self.fraud_kb.match_patterns(q, rule_id=rule_id)
            return ExecutionPlan(
                intent="AUTONOMOUS_INVESTIGATION",
                matched_rule_id=rule_id,
                matched_fraud_patterns=[p.id for p in patterns],
                steps=[
                    "Step 1: Generate investigative hypotheses from rule intelligence & fraud KB",
                    "Step 2: Determine required evidence (transactions, devices/events, merchants, customer history)",
                    "Step 3: Dynamically generate schema-driven BigQuery SQL per evidence target",
                    "Step 4: Collect and mask retrieved evidence",
                    "Step 5: Validate supporting vs contradictory evidence against hypotheses",
                    "Step 6: Compute Investigation Confidence and synthesize final findings",
                ],
                reasoning="Triggered 6-step autonomous investigation workflow.",
            )

        # 3. Ambiguity check ONLY when standalone & no active context entity
        if not has_active_entity:
            rev_amb = re.search(r"\brevenue\s+(?:for|of)\s+([A-Z]{2,4})\b", q, re.IGNORECASE)
            if rev_amb:
                entity = rev_amb.group(1).upper()
                return ExecutionPlan(
                    intent="CLARIFICATION",
                    is_ambiguous=True,
                    clarification_question=f"'{entity}' could refer to multiple business entities. Please select the target entity:",
                    clarification_options=[
                        {"label": f"Customer {entity}", "value": f"Show revenue for customer {entity}", "description": "Customer cardholder spend"},
                        {"label": f"Merchant {entity}", "value": f"Show revenue for merchant {entity}", "description": "Merchant settlement volume"},
                        {"label": f"Business Unit {entity}", "value": f"Show revenue for business unit {entity}", "description": "Corporate division"},
                    ],
                    reasoning="Ambiguous short entity code in standalone mode.",
                )

        # 4. Knowledge / Rule / Greeting direct answers
        has_greeting = any(
            g in q_lower for g in ("hello", "hi", "hey", "help", "what can you do", "what questions can i ask", "capabilities")
        )
        has_data_kw = any(
            k in q_lower for k in ("customer", "revenue", "spend", "transaction", "dispute", "alert", "policy", "purchase", "report")
        )
        if has_greeting and not has_data_kw and not has_active_entity:
            return ExecutionPlan(
                intent="DIRECT_ANSWER",
                direct_response=(
                    "Hello! I am your Fraud Investigation Copilot & AI Business Analyst. "
                    "I operate in Standalone Mode for domain Q&A, dynamic BigQuery analytics, and executive/weekly reporting, "
                    "and in Context-Aware Mode when you open an Alert, Customer, or Case screen.\n"
                    "Try asking:\n"
                    "• 'Investigate this alert' (when viewing an alert)\n"
                    "• 'Give me all details of customer CUST_0001'\n"
                    "• 'Explain Card Testing fraud pattern'\n"
                    "• 'Generate weekly fraud report'"
                ),
                reasoning="Greeting or capability overview request.",
            )

        if "what is rule" in q_lower or "explain rule" in q_lower:
            return ExecutionPlan(
                intent="KNOWLEDGE_EXPLANATION",
                direct_response=self._explain_rule(q_lower),
                reasoning="Rule intelligence explanation requested.",
            )

        is_deictic_case_ref = any(tok in q_lower for tok in ("this alert", "this case", "this customer", "here", "alt-", "cust_", "c_"))
        if any(p in q_lower for p in ("explain ", "what is ", "how do you investigate ")) and not is_deictic_case_ref:
            matched = self.fraud_kb.match_patterns(q)
            if matched:
                pat = matched[0]
                indicators = "\n".join(f"• {i}" for i in pat.common_indicators)
                checklist = "\n".join(f"• {c}" for c in pat.investigation_checklist)
                return ExecutionPlan(
                    intent="KNOWLEDGE_EXPLANATION",
                    matched_fraud_patterns=[pat.id],
                    direct_response=(
                        f"**{pat.name}**\n{pat.description}\n\n"
                        f"**Common Indicators:**\n{indicators}\n\n"
                        f"**Investigation Checklist:**\n{checklist}"
                    ),
                    reasoning=f"Fraud Knowledge Base explanation for {pat.name}.",
                )

        # 5. Optional LLM refinement if configured
        if self.genai_client and not has_data_kw and not has_active_entity:
            try:
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=(
                        f"Active Context:\n{context.to_prompt_summary()}\n\n"
                        f"Conversation:\n{conversation_history or '(none)'}\n\n"
                        f"Question: {q}"
                    ),
                    config=genai_types.GenerateContentConfig(
                        system_instruction=PLANNER_SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                if resp.text:
                    parsed = json.loads(resp.text)
                    intent = parsed.get("intent", "DATABASE_QUERY")
                    if intent in ("DIRECT_ANSWER", "CLARIFICATION", "KNOWLEDGE_EXPLANATION"):
                        return ExecutionPlan(
                            intent=intent,
                            is_ambiguous=bool(parsed.get("is_ambiguous")),
                            clarification_question=parsed.get("clarification_question"),
                            clarification_options=parsed.get("clarification_options") or [],
                            direct_response=parsed.get("direct_response"),
                            reasoning=parsed.get("reasoning", "LLM planned response."),
                        )
            except Exception as e:
                logger.debug(f"Planner LLM fallback: {e}")

        # 6. Default: Schema-driven Database Query
        return ExecutionPlan(
            intent="DATABASE_QUERY",
            steps=[
                "Resolve relevant tables from schema_context.yaml",
                "Generate read-only BigQuery SQL incorporating active context",
                "Validate SQL safety & RBAC permissions",
                "Execute query, mask PII, and synthesize executive summary",
            ],
            reasoning="Analytical or entity lookup query requiring BigQuery retrieval.",
        )

    @staticmethod
    def _detect_report_type(q_lower: str, has_active_entity: bool) -> Literal["weekly", "executive", "customer", "sar"]:
        if "sar" in q_lower or "suspicious activity" in q_lower:
            return "sar"
        if "weekly" in q_lower:
            return "weekly"
        if "executive" in q_lower:
            return "executive"
        if "customer" in q_lower or has_active_entity:
            return "customer"
        return "weekly"

    def _explain_rule(self, q_lower: str) -> str:
        for rule in self.rule_repo.list_rules():
            if rule.rule_id.lower() in q_lower or rule.rule_name.lower() in q_lower or rule.display_name.lower() in q_lower:
                signals = ", ".join(rule.investigation_strategy.get("primary_signals", []))
                return (
                    f"**Rule {rule.rule_id} ({rule.display_name})**: {rule.description}\n"
                    f"Primary Signals: {signals or 'See rule playbook.'}"
                )
        summaries = ", ".join(f"{r.rule_id} ({r.display_name})" for r in self.rule_repo.list_rules())
        return f"Card Risk Tracker monitors rules: {summaries}. Which rule would you like details on?"
