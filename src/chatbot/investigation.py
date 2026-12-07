"""
src/chatbot/investigation.py
Planning, Hypothesis Reasoning, Investigation Confidence, 360-degree Evidence Plugins,
and Autonomous Investigation Engine with LLM reasoning and non-redundant synthesis.
"""

import json
import logging
import math
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Literal, Optional, Tuple
from uuid import uuid4

from google.genai import types as genai_types
from pydantic import BaseModel, Field

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.knowledge import (
    FraudKnowledgeBase,
    RuleIntelligenceRepository,
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
)
from src.chatbot.sql_engine import DynamicSQLGenerator, ReadOnlyQueryExecutor

logger = logging.getLogger("card_risk.chatbot.investigation")

IntentType = Literal[
    "AUTONOMOUS_INVESTIGATION",
    "REPORT_GENERATION",
    "KNOWLEDGE_EXPLANATION",
    "DATABASE_QUERY",
    "CLARIFICATION",
    "DIRECT_ANSWER",
    "OUT_OF_SCOPE",
]


def _fmt_inr(val: Any) -> str:
    try:
        num = float(val)
        return f"₹{num:,.2f}" if num % 1 else f"₹{int(num):,}"
    except (TypeError, ValueError):
        return str(val)


def _extract_usage(resp: Any) -> Dict[str, int]:
    usage = getattr(resp, "usage_metadata", None)
    if not usage:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    p = int(getattr(usage, "prompt_token_count", 0) or 0)
    c = int(getattr(usage, "candidates_token_count", 0) or 0)
    t = int(getattr(usage, "total_token_count", 0) or (p + c))
    return {"prompt_tokens": p, "completion_tokens": c, "total_tokens": t}


class StepTrace(BaseModel):
    step_number: int
    step_name: str
    status: Literal["COMPLETED", "SKIPPED", "FAILED"] = "COMPLETED"
    summary: str
    duration_ms: float = 0.0
    details: List[str] = Field(default_factory=list)


# --- Planner ---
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
    token_usage: Dict[str, int] = Field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})


class ExecutionPlanner:
    """Routes Standalone and Context-Aware requests to investigation, reporting, knowledge, or SQL."""

    def __init__(
        self,
        fraud_kb: Optional[FraudKnowledgeBase] = None,
        rule_repo: Optional[RuleIntelligenceRepository] = None,
        genai_client: Any = None,
        model_name: str = "gemini-3.5-flash",
    ):
        self.fraud_kb = fraud_kb or get_fraud_knowledge_base()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()
        self.genai_client = genai_client
        self.model_name = model_name

    def plan(self, question: str, context: SharedInvestigationContext) -> ExecutionPlan:
        q = (question or "").strip()
        if not q:
            return ExecutionPlan(
                intent="CLARIFICATION",
                is_ambiguous=True,
                clarification_question="Please enter a question.",
                reasoning="The request is empty.",
            )

        if not self.genai_client:
            return ExecutionPlan(
                intent="OUT_OF_SCOPE",
                direct_response="The chatbot is unavailable because no language model is configured.",
                reasoning="No GenAI client is configured.",
            )

        system_instruction = """You classify and answer requests for a credit-card fraud and risk analytics chatbot.
The chatbot is in scope ONLY for:
- credit card fraud, AML, disputes, chargebacks, repayments, merchants, customers, transactions, alerts, account events, notes, and fraud-rule analytics in the configured BigQuery warehouse
- fraud investigations and analyst reports
- explanations about concepts/rules already used by this platform

Classify the request as JSON with these fields:
- intent: one of DATABASE_QUERY, AUTONOMOUS_INVESTIGATION, REPORT_GENERATION, KNOWLEDGE_EXPLANATION, CLARIFICATION, DIRECT_ANSWER, OUT_OF_SCOPE
- report_type: weekly, executive, customer, or sar (only for REPORT_GENERATION)
- is_ambiguous: true if the request lacks enough target/entity/time scope to answer safely
- clarification_question: concise question if ambiguous
- direct_response: short direct answer or a clear out-of-scope response if relevant
- reasoning: concise routing rationale

Rules:
- Treat generic chat and platform help as DIRECT_ANSWER.
- Use DATABASE_QUERY for a request that can be answered from warehouse data.
- Use AUTONOMOUS_INVESTIGATION when the user asks to assess, investigate, or verify fraud risk for an alert/customer/case.
- Use REPORT_GENERATION only for an explicit report request.
- Use OUT_OF_SCOPE for unrelated topics such as coding, weather, sports, current news, or general requests outside credit-card fraud/risk analytics.
- Prefer CLARIFICATION when an apparently valid warehouse request omits the required entity or period and cannot be inferred from active context.
- Do not invent IDs, entities, report data, or facts.
- Return only valid JSON."""

        try:
            resp = self.genai_client.models.generate_content(
                model=self.model_name,
                contents=(
                    f"Active context:\n{context.to_prompt_summary()}\n\n"
                    f"User request:\n{q}"
                ),
                config=genai_types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    temperature=0.0,
                ),
            )
            usage = _extract_usage(resp)
            data = json.loads(resp.text or "{}")

            intent = data.get("intent", "OUT_OF_SCOPE")
            valid_intents = {
                "AUTONOMOUS_INVESTIGATION", "REPORT_GENERATION", "KNOWLEDGE_EXPLANATION",
                "DATABASE_QUERY", "CLARIFICATION", "DIRECT_ANSWER", "OUT_OF_SCOPE",
            }
            if intent not in valid_intents:
                intent = "OUT_OF_SCOPE"

            report_type = data.get("report_type")
            if report_type not in ("weekly", "executive", "customer", "sar"):
                report_type = None

            plan = ExecutionPlan(
                intent=intent,
                report_type=report_type,
                is_ambiguous=bool(data.get("is_ambiguous", False)),
                clarification_question=data.get("clarification_question") or None,
                direct_response=data.get("direct_response") or None,
                steps=["Interpret the request", "Use the available platform context", "Answer safely"],
                reasoning=data.get("reasoning") or "LLM intent classification.",
                token_usage=usage,
            )

            if intent == "AUTONOMOUS_INVESTIGATION":
                plan.matched_rule_id = context.alert.rule_id
                plan.matched_fraud_patterns = [p.id for p in self.fraud_kb.match_patterns(q, rule_id=context.alert.rule_id)]
                plan.steps = [
                    "Step 1: Generate investigative hypotheses",
                    "Step 2: Select 360-degree evidence targets",
                    "Step 3: Dynamically generate schema-driven BigQuery SQL",
                    "Step 4: Collect and mask evidence across warehouse tables",
                    "Step 5: Validate hypotheses and decide verdict",
                    "Step 6: Compute Investigation Confidence and synthesize briefing",
                ]
            return plan
        except Exception as e:
            logger.warning(f"LLM intent classification failed: {e}")
            return ExecutionPlan(
                intent="OUT_OF_SCOPE",
                direct_response="I could not determine whether this request is within the fraud-risk assistant's scope. Please rephrase it.",
                reasoning="LLM classification was unavailable or invalid.",
            )

#     def plan(self, question: str, context: SharedInvestigationContext) -> ExecutionPlan:
#         q = (question or "").strip()
#         q_lower = q.lower()
#         has_active_entity = bool(context.alert.alert_id or context.customer.customer_id)

#         if any(
#             kw in q_lower
#             for kw in (
#                 "sar note", "sar notes", "suspicious activity report",
#                 "weekly fraud report", "weekly report", "executive report",
#                 "customer report", "fraud report",
#             )
#         ):
#             rtype: Literal["weekly", "executive", "customer", "sar"] = (
#                 "sar" if ("sar" in q_lower or "suspicious activity" in q_lower)
#                 else "weekly" if "weekly" in q_lower
#                 else "executive" if "executive" in q_lower
#                 else "customer" if ("customer" in q_lower or has_active_entity)
#                 else "weekly"
#             )
#             return ExecutionPlan(
#                 intent="REPORT_GENERATION",
#                 report_type=rtype,
#                 steps=[f"Build {rtype} report from BigQuery & active context"],
#                 reasoning=f"Detected {rtype} report generation request.",
#             )

#         investigation_triggers = (
#             "investigat", "suspicious", "red flag", "deep dive", "assess risk",
#             "is this fraud", "should we escalate", "escalate or clear", "legitimate",
#             "what happened", "hypothes", "summarize this case", "summarize case",
#             "summarize this alert", "summarize alert", "explain this alert", "explain alert",
#             "analyze this alert", "analyse this alert", "analyze alert", "analyse alert",
#             "check this alert", "review this alert", "look into this alert", "look into alert",
#             "check this case", "review this case", "analyze this case", "analyse this case",
#         )
#         if any(t in q_lower for t in investigation_triggers) and (
#             has_active_entity or re.search(r"\b(?:ALT[-_][A-Za-z0-9\-_]+|CUST[-_]?\d+|C_?\d{3,5})\b", q, re.IGNORECASE)
#         ):
#             return self._build_investigation_plan(q, context)

#         if not has_active_entity:
#             rev_amb = re.search(r"\brevenue\s+(?:for|of)\s+([A-Z]{2,4})\b", q, re.IGNORECASE)
#             if rev_amb:
#                 entity = rev_amb.group(1).upper()
#                 return ExecutionPlan(
#                     intent="CLARIFICATION",
#                     is_ambiguous=True,
#                     clarification_question=f"'{entity}' could refer to multiple business entities. Please choose:",
#                     clarification_options=[
#                         {"label": f"Customer {entity}", "value": f"Show revenue for customer {entity}", "description": "Customer cardholder spend"},
#                         {"label": f"Merchant {entity}", "value": f"Show revenue for merchant {entity}", "description": "Merchant settlement volume"},
#                         {"label": f"Business Unit {entity}", "value": f"Show revenue for business unit {entity}", "description": "Corporate division"},
#                     ],
#                     reasoning="Ambiguous entity code in standalone mode.",
#                 )

#         has_greeting = any(g in q_lower for g in ("hello", "hi", "hey", "help", "what can you do", "what questions can i ask", "capabilities"))
#         has_data_kw = any(k in q_lower for k in ("customer", "revenue", "spend", "transaction", "dispute", "alert", "policy", "purchase", "report"))
#         if has_greeting and not has_data_kw and not has_active_entity:
#             return ExecutionPlan(
#                 intent="DIRECT_ANSWER",
#                 direct_response=(
#                     "Hello! I am your Fraud Investigation Copilot. "
#                     "Ask me general fraud questions, run analytics queries, generate reports, "
#                     "or open an alert to say 'Investigate this alert' or 'Generate SAR notes'."
#                 ),
#                 reasoning="Greeting or capability request.",
#             )

#         if "what is rule" in q_lower or "explain rule" in q_lower:
#             for rule in self.rule_repo.list_rules():
#                 if rule.rule_id.lower() in q_lower or rule.rule_name.lower() in q_lower or rule.display_name.lower() in q_lower:
#                     signals = ", ".join(rule.investigation_strategy.get("primary_signals", []))
#                     return ExecutionPlan(
#                         intent="KNOWLEDGE_EXPLANATION",
#                         direct_response=f"**Rule {rule.rule_id} ({rule.display_name})**: {rule.description}\nPrimary Signals: {signals}",
#                         reasoning="Rule explanation requested.",
#                     )
#             summaries = ", ".join(f"{r.rule_id} ({r.display_name})" for r in self.rule_repo.list_rules())
#             return ExecutionPlan(
#                 intent="KNOWLEDGE_EXPLANATION",
#                 direct_response=f"Monitored fraud rules: {summaries}.",
#                 reasoning="Rule overview requested.",
#             )

#         is_case_ref = any(tok in q_lower for tok in ("this alert", "this case", "this customer", "here", "alt-", "cust_", "c_"))
#         if any(p in q_lower for p in ("explain ", "what is ", "how do you investigate ")) and not is_case_ref:
#             matched = self.fraud_kb.match_patterns(q)
#             if matched:
#                 pat = matched[0]
#                 indicators = "\n".join(f"• {i}" for i in pat.common_indicators)
#                 checklist = "\n".join(f"• {c}" for c in pat.investigation_checklist)
#                 return ExecutionPlan(
#                     intent="KNOWLEDGE_EXPLANATION",
#                     matched_fraud_patterns=[pat.id],
#                     direct_response=f"**{pat.name}**\n{pat.description}\n\n**Common Indicators:**\n{indicators}\n\n**Investigation Checklist:**\n{checklist}",
#                     reasoning=f"Fraud Knowledge Base explanation for {pat.name}.",
#                 )

#         if self.genai_client and has_active_entity and not any(
#             kw in q_lower for kw in ("show ", "list ", "get ", "select ", "count ", "top ")
#         ):
#             try:
#                 resp = self.genai_client.models.generate_content(
#                     model=self.model_name,
#                     contents=f"Context:\n{context.to_prompt_summary()}\n\nUser message: {q}",
#                     config=genai_types.GenerateContentConfig(
#                         system_instruction=(
#                             "Classify user intent strictly as JSON {\"intent\": \"AUTONOMOUS_INVESTIGATION\" | \"DATABASE_QUERY\"}. "
#                             "Choose AUTONOMOUS_INVESTIGATION if the user wants to investigate, evaluate, verify, or assess fraud risk for the active alert/case."
#                         ),
#                         response_mime_type="application/json",
#                         temperature=0.0,
#                     ),
#                 )
#                 usage = _extract_usage(resp)
#                 if resp.text and json.loads(resp.text).get("intent") == "AUTONOMOUS_INVESTIGATION":
#                     plan = self._build_investigation_plan(q, context)
#                     plan.token_usage = usage
#                     return plan
#             except Exception as e:
#                 logger.debug(f"Planner LLM routing fallback: {e}")

#         return ExecutionPlan(
#             intent="DATABASE_QUERY",
#             steps=["Resolve schema from schema_context.yaml", "Generate & validate read-only SQL", "Execute & summarize"],
#             reasoning="Analytical query requiring BigQuery retrieval.",
#         )

#     def _build_investigation_plan(self, question: str, context: SharedInvestigationContext) -> ExecutionPlan:
#         rule_id = context.alert.rule_id
#         patterns = self.fraud_kb.match_patterns(question, rule_id=rule_id)
#         return ExecutionPlan(
#             intent="AUTONOMOUS_INVESTIGATION",
#             matched_rule_id=rule_id,
#             matched_fraud_patterns=[p.id for p in patterns],
#             steps=[
#                 "Step 1: Generate investigative hypotheses",
#                 "Step 2: Select 360-degree evidence targets",
#                 "Step 3: Dynamically generate schema-driven BigQuery SQL",
#                 "Step 4: Collect and mask evidence across warehouse tables",
#                 "Step 5: Validate hypotheses and decide verdict",
#                 "Step 6: Compute Investigation Confidence and synthesize briefing",
#             ],
#             reasoning="Triggered 6-step autonomous investigation workflow.",
#         )


# --- Confidence Framework ---
class ConfidenceBreakdown(BaseModel):
    evidence_collected_score: int = 0
    consistency_score: int = 0
    missing_info_penalty: int = 0
    contradiction_penalty: int = 0


class InvestigationConfidence(BaseModel):
    score: int = Field(ge=0, le=100)
    level: Literal["HIGH", "MEDIUM", "LOW"]
    label: str = "Investigation Confidence"
    reason: str
    breakdown: ConfidenceBreakdown = Field(default_factory=ConfidenceBreakdown)


class ConfidenceCalculator:
    @staticmethod
    def calculate(
        supporting_evidence: List[str],
        risk_indicators: List[str],
        contradictory_evidence: List[str],
        queries_succeeded: int,
        queries_attempted: int,
        missing_sources: List[str],
        non_empty_sources: int = 0,
        total_rows_collected: int = 0,
        observed_value: Optional[float] = None,
        threshold_value: Optional[float] = None,
    ) -> InvestigationConfidence:
        source_ratio = (non_empty_sources / queries_attempted) if queries_attempted else 0.0
        coverage_pts = round(source_ratio * 20)
        depth_pts = min(15, round(math.log1p(max(0, total_rows_collected)) * 4))
        evidence_score = min(35, coverage_pts + depth_pts)

        if risk_indicators:
            risk_pts = min(22, len(risk_indicators) * 5 + 2)
            if observed_value is not None and threshold_value is not None and threshold_value > 0:
                ratio = float(observed_value) / float(threshold_value)
                severity_pts = min(13, max(2, round(ratio * 4)))
            else:
                severity_pts = min(10, len(supporting_evidence) * 2)
            strength_pts = min(35, risk_pts + severity_pts)
        else:
            strength_pts = min(25, len(supporting_evidence) * 4 + len(contradictory_evidence) * 5)

        if risk_indicators:
            consistency_score = round(25 * (len(risk_indicators) / (len(risk_indicators) + len(contradictory_evidence))))
        elif contradictory_evidence or supporting_evidence:
            consistency_score = min(25, 10 + len(contradictory_evidence) * 5 + len(supporting_evidence) * 2)
        else:
            consistency_score = 10

        missing_penalty = min(20, len(missing_sources) * 6)
        if queries_attempted > 0 and queries_succeeded < queries_attempted:
            missing_penalty = min(25, missing_penalty + (queries_attempted - queries_succeeded) * 5)
        contradiction_penalty = min(18, len(contradictory_evidence) * 6) if (risk_indicators and contradictory_evidence) else 0

        raw_score = max(15, min(97, 8 + evidence_score + strength_pts + consistency_score - missing_penalty - contradiction_penalty))
        level: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH" if raw_score >= 75 else ("MEDIUM" if raw_score >= 50 else "LOW")

        parts = [
            f"{len(risk_indicators)} risk indicator(s) across {non_empty_sources}/{max(1, queries_attempted)} source(s) ({total_rows_collected} rows)"
            if risk_indicators else f"{len(supporting_evidence)} factual record(s) across {non_empty_sources}/{max(1, queries_attempted)} source(s)",
            f"{len(contradictory_evidence)} mitigating/contradictory factor(s)" if contradictory_evidence else "no contradictory signals",
        ]
        if missing_sources:
            parts.append(f"empty core sources: {', '.join(missing_sources[:3])}")

        return InvestigationConfidence(
            score=raw_score,
            level=level,
            reason="; ".join(parts).capitalize() + ".",
            breakdown=ConfidenceBreakdown(
                evidence_collected_score=evidence_score + strength_pts,
                consistency_score=consistency_score,
                missing_info_penalty=missing_penalty,
                contradiction_penalty=contradiction_penalty,
            ),
        )


# --- Investigation Models & Plugins ---
class Hypothesis(BaseModel):
    id: str
    name: str
    description: str
    required_evidence: List[str] = Field(default_factory=list)
    indicators: List[str] = Field(default_factory=list)
    status: Literal["SUPPORTED", "DISPROVEN", "INCONCLUSIVE"] = "INCONCLUSIVE"
    finding_summary: str = ""


class EvidenceQueryStep(BaseModel):
    evidence_target: str
    hypothesis_id: str
    sql: str
    status: str
    rows_returned: int = 0
    tables_accessed: List[str] = Field(default_factory=list)
    execution_time_ms: float = 0.0
    sample_rows: List[Dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None


class InvestigationFindings(BaseModel):
    investigation_id: str
    alert_id: Optional[str] = None
    customer_id: Optional[str] = None
    rule_id: Optional[str] = None
    executive_summary: str
    supporting_evidence: List[str] = Field(default_factory=list)
    risk_indicators: List[str] = Field(default_factory=list)
    contradictory_evidence: List[str] = Field(default_factory=list)
    customer_questions: List[str] = Field(default_factory=list)
    final_recommendation: Literal["ESCALATE", "VERIFY", "CLEAR"]
    confidence_level: InvestigationConfidence
    hypotheses_evaluated: List[Hypothesis] = Field(default_factory=list)
    queries_executed: List[EvidenceQueryStep] = Field(default_factory=list)
    reasoning_steps: List[str] = Field(default_factory=list)
    step_traces: List[StepTrace] = Field(default_factory=list)
    sar_notes: Optional[str] = None


class EvidenceTarget:
    def __init__(self, key: str, goal: str, hypothesis_id: str):
        self.key = key
        self.goal = goal
        self.hypothesis_id = hypothesis_id


class InvestigationPlugin(ABC):
    plugin_id: str = "base"

    @abstractmethod
    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool: ...

    @abstractmethod
    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]: ...


class CoreTimelinePlugin(InvestigationPlugin):
    plugin_id = "core_timeline"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return bool(context.customer.customer_id or context.alert.alert_id)

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [
            EvidenceTarget("transactions", "Retrieve recent transactions, amounts, channels, cities, and status", "H_VELOCITY_FRAUD"),
            EvidenceTarget("monthly_summary", "Retrieve monthly spend vs repayment velocity and cash/third-party repayment totals", "H_MULE_ACTIVITY"),
            EvidenceTarget("account_events", "Retrieve recent account security events (phone, email, password changes)", "H_ACCOUNT_TAKEOVER"),
            EvidenceTarget("notes", "Retrieve customer support notes and travel notices", "H_LEGITIMATE_BEHAVIOUR"),
        ]


class MerchantRiskPlugin(InvestigationPlugin):
    plugin_id = "merchant_risk"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return bool(context.customer.customer_id or context.alert.alert_id)

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [EvidenceTarget("merchants", "Check merchant risk tier and cards_later_defrauded links", "H_MERCHANT_COLLUSION")]


class DisputeHistoryPlugin(InvestigationPlugin):
    plugin_id = "dispute_history"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return bool(context.customer.customer_id or context.alert.alert_id)

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [EvidenceTarget("disputes", "Retrieve customer dispute history and outcomes", "H_FRIENDLY_FRAUD")]


class AmlRepaymentPlugin(InvestigationPlugin):
    plugin_id = "aml_repayment"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return bool(context.customer.customer_id or context.alert.alert_id)

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [EvidenceTarget("repayments", "Retrieve card repayments, payment method, and payer identity", "H_MULE_ACTIVITY")]


SYNTHESIS_PROMPT = """You are a Fraud Investigation Copilot Analyst.
Given the question, SQL, and masked BigQuery rows, return JSON:
{"business_summary": "1-2 clear sentences with INR amounts and risk context.", "result_highlights": ["bullet 1", "bullet 2"]}"""

INVESTIGATION_REASONING_PROMPT = """You are a Lead Fraud Investigation Analyst conducting a thorough, independent audit of an alert.
Analyze ALL provided evidence strictly from the warehouse records — do NOT invent any IDs, amounts, or events.

Rules for your decision:
- ESCALATE: Any confirmed red flag (security event before spike, skimming/compromised merchant link, impossible travel without travel proof, rejected repeat disputes / friendly fraud, structured CASH deposits <50k, third-party repayments, or refund/wire request).
- CLEAR: Zero red flags AND concrete legitimate proof (active travel notice, flight/hotel bookings, or verified own-account repayment + normal home-city spend).
- VERIFY: Unexplained anomaly without hard red flags and without clear legitimate proof.

Non-redundancy rules:
- `executive_summary`: 2-3 clear sentences summarizing what triggered the alert, the decisive root cause, and why the verdict follows. Do NOT copy bullets verbatim.
- `risk_indicators`: Unique red flags only (each citing specific IDs/amounts/names/dates).
- `supporting_evidence`: Unique baseline & factual context ONLY (customer profile, monthly spend vs repayment comparison, transaction timeline summary, notes). Never repeat `risk_indicators` here, and never write vague row counts like "Retrieved 1 record".
- `contradictory_evidence`: Genuine mitigating/benign facts only.
- `hypotheses`: For each hypothesis ID provided, return its `status` ("SUPPORTED" | "DISPROVEN" | "INCONCLUSIVE") and a concise, DISTINCT `finding_summary` specific to that hypothesis (never repeat the exact same sentence across two hypotheses).
- `customer_questions`: 2-3 targeted questions ONLY if `final_recommendation` is "VERIFY", else [].

Return strict JSON:
{
  "final_recommendation": "ESCALATE" | "VERIFY" | "CLEAR",
  "executive_summary": "...",
  "risk_indicators": ["..."],
  "supporting_evidence": ["..."],
  "contradictory_evidence": ["..."],
  "hypotheses": [{"id": "...", "status": "SUPPORTED"|"DISPROVEN"|"INCONCLUSIVE", "finding_summary": "..."}],
  "customer_questions": ["..."]
}"""


class AutonomousInvestigationEngine:
    """Runs the 6-step autonomous 360-degree fraud investigation with step traces and non-redundant findings."""

    def __init__(
        self,
        sql_generator: DynamicSQLGenerator,
        query_executor: ReadOnlyQueryExecutor,
        genai_client: Any = None,
        model_name: str = "gemini-3.5-flash",
    ):
        self.sql_generator = sql_generator
        self.query_executor = query_executor
        self.genai_client = genai_client
        self.model_name = model_name
        self.fraud_kb = get_fraud_knowledge_base()
        self.rule_repo = get_rule_intelligence_repository()
        self.plugins: List[InvestigationPlugin] = [
            CoreTimelinePlugin(),
            MerchantRiskPlugin(),
            DisputeHistoryPlugin(),
            AmlRepaymentPlugin(),
        ]

    def register_plugin(self, plugin: InvestigationPlugin) -> None:
        self.plugins.append(plugin)

    def investigate(self, context: SharedInvestigationContext, question: str = "Investigate this alert") -> Dict[str, Any]:
        inv_id = f"INV-{uuid4().hex[:10]}"
        steps: List[str] = []
        step_traces: List[StepTrace] = []
        token_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        # Step 1: Hypotheses
        t1 = time.perf_counter()
        hypotheses = self._generate_hypotheses(context, question)
        s1_summary = f"Generated {len(hypotheses)} hypotheses: " + ", ".join(h.name for h in hypotheses)
        steps.append(f"Step 1 (Hypotheses): {s1_summary}")
        step_traces.append(StepTrace(
            step_number=1, step_name="Hypothesis Generation", status="COMPLETED",
            summary=s1_summary, duration_ms=round((time.perf_counter() - t1) * 1000, 2),
            details=[f"{h.name}: {h.description}" for h in hypotheses],
        ))

        # Step 2: 360 Evidence Plan via plugins
        t2 = time.perf_counter()
        targets: List[EvidenceTarget] = []
        seen = set()
        for p in self.plugins:
            if p.matches(context, question):
                for t in p.evidence_targets(context):
                    if t.key not in seen:
                        seen.add(t.key)
                        targets.append(t)
        s2_summary = f"Selected {len(targets)} evidence sources: " + ", ".join(t.key for t in targets)
        steps.append(f"Step 2 (Evidence Plan): {s2_summary}")
        step_traces.append(StepTrace(
            step_number=2, step_name="360° Evidence Plan", status="COMPLETED",
            summary=s2_summary, duration_ms=round((time.perf_counter() - t2) * 1000, 2),
            details=[f"{t.key} -> {t.goal}" for t in targets],
        ))

        # Step 3 & Step 4: Dynamic SQL Generation & Collection
        t3 = time.perf_counter()
        collected: Dict[str, List[Dict[str, Any]]] = {}
        queries_executed: List[EvidenceQueryStep] = []
        missing: List[str] = []
        succeeded = 0
        sql_details: List[str] = []
        collect_details: List[str] = []

        for target in targets:
            sql, usage = self.sql_generator.generate_for_evidence(
                target.hypothesis_id, target.goal, context, evidence_key=target.key
            )
            for k in token_totals:
                token_totals[k] += usage.get(k, 0)
            sql_details.append(f"{target.key}: {sql.splitlines()[0][:90]}...")
            try:
                rows, val, metric = self.query_executor.execute_readonly_query(
                    sql=sql, user_question=f"[{inv_id}] {target.goal}", request_limit=50, mask_pii=True
                )
                collected[target.key] = rows
                succeeded += 1
                if not rows and target.key == "transactions":
                    missing.append(target.key)
                collect_details.append(f"{target.key}: {len(rows)} row(s) in {metric.execution_time_ms}ms")
                queries_executed.append(
                    EvidenceQueryStep(
                        evidence_target=target.key,
                        hypothesis_id=target.hypothesis_id,
                        sql=val.sanitized_sql,
                        status="EXECUTED",
                        rows_returned=len(rows),
                        tables_accessed=val.tables_accessed,
                        execution_time_ms=metric.execution_time_ms,
                        sample_rows=rows[:10],
                    )
                )
            except Exception as exc:
                missing.append(target.key)
                collect_details.append(f"{target.key}: FAILED ({exc})")
                queries_executed.append(
                    EvidenceQueryStep(
                        evidence_target=target.key,
                        hypothesis_id=target.hypothesis_id,
                        sql=sql,
                        status="FAILED",
                        error=str(exc),
                    )
                )

        sql_collect_ms = round((time.perf_counter() - t3) * 1000, 2)
        steps.append(f"Steps 3-4 (SQL & Collection): Executed {succeeded}/{len(targets)} queries.")
        step_traces.append(StepTrace(
            step_number=3, step_name="Dynamic SQL Generation", status="COMPLETED",
            summary=f"Compiled {len(targets)} schema-driven BigQuery SQL queries.",
            duration_ms=round(sql_collect_ms * 0.35, 2), details=sql_details,
        ))
        step_traces.append(StepTrace(
            step_number=4, step_name="Evidence Collection & PII Masking",
            status="COMPLETED" if succeeded == len(targets) else "FAILED",
            summary=f"Executed {succeeded}/{len(targets)} read-only queries ({sum(len(r) for r in collected.values())} total rows).",
            duration_ms=round(sql_collect_ms * 0.65, 2), details=collect_details,
        ))

        # Step 5: Deep Reasoning (LLM when available, else deterministic) & Hypothesis Validation
        t5 = time.perf_counter()
        reason_out, reason_tokens = self._reason_over_evidence(context, hypotheses, collected)
        for k in token_totals:
            token_totals[k] += reason_tokens.get(k, 0)

        supporting = reason_out["supporting_evidence"]
        risks = reason_out["risk_indicators"]
        contradictory = reason_out["contradictory_evidence"]
        verdict = reason_out["final_recommendation"]
        customer_questions = reason_out["customer_questions"]

        # Safety invariant: never CLEAR if risk indicators exist
        if verdict == "CLEAR" and risks:
            verdict = "ESCALATE" if len(risks) >= 2 else "VERIFY"

        steps.append(f"Step 5 (Reasoning & Validation): Verdict={verdict} | Risks={len(risks)} | Mitigating={len(contradictory)}")
        step_traces.append(StepTrace(
            step_number=5, step_name="Hypothesis Validation & Decision", status="COMPLETED",
            summary=f"Verdict: {verdict} ({len(risks)} risk signal(s), {len(contradictory)} mitigating factor(s)).",
            duration_ms=round((time.perf_counter() - t5) * 1000, 2),
            details=[f"[{h.status}] {h.name}: {h.finding_summary}" for h in hypotheses],
        ))

        # Step 6: Confidence Calculation & Executive Summary
        t6 = time.perf_counter()
        non_empty_sources = sum(1 for rows in collected.values() if rows)
        total_rows_collected = sum(len(rows) for rows in collected.values())
        confidence = ConfidenceCalculator.calculate(
            supporting, risks, contradictory, succeeded, len(targets), missing,
            non_empty_sources=non_empty_sources,
            total_rows_collected=total_rows_collected,
            observed_value=context.alert.observed_value,
            threshold_value=context.alert.threshold_value,
        )
        exec_summary = reason_out["executive_summary"]
        sar_notes = (
            f"SAR Narrative — Alert: {context.alert.alert_id or 'N/A'} | Customer: {context.customer.customer_id or 'N/A'} | "
            f"Rule: {context.alert.rule_id or 'N/A'} | Verdict: {verdict} ({confidence.score}% Investigation Confidence). "
            f"{exec_summary}"
        )
        steps.append(f"Step 6 (Confidence & Synthesis): {confidence.score}% ({confidence.level}). {confidence.reason}")
        step_traces.append(StepTrace(
            step_number=6, step_name="Confidence & Report Synthesis", status="COMPLETED",
            summary=f"Investigation Confidence: {confidence.score}% ({confidence.level}). {confidence.reason}",
            duration_ms=round((time.perf_counter() - t6) * 1000, 2),
            details=[
                f"Evidence & Depth Score: {confidence.breakdown.evidence_collected_score}",
                f"Consistency Score: {confidence.breakdown.consistency_score}",
                f"Penalties: Missing=-{confidence.breakdown.missing_info_penalty}, Contradiction=-{confidence.breakdown.contradiction_penalty}",
            ],
        ))

        findings = InvestigationFindings(
            investigation_id=inv_id,
            alert_id=context.alert.alert_id,
            customer_id=context.customer.customer_id,
            rule_id=context.alert.rule_id,
            executive_summary=exec_summary,
            supporting_evidence=supporting,
            risk_indicators=risks,
            contradictory_evidence=contradictory,
            customer_questions=customer_questions if verdict == "VERIFY" else [],
            final_recommendation=verdict,
            confidence_level=confidence,
            hypotheses_evaluated=hypotheses,
            queries_executed=queries_executed,
            reasoning_steps=steps,
            step_traces=step_traces,
            sar_notes=sar_notes,
        )
        return {
            "findings": findings,
            "token_usage": token_totals,
            "collected_rows": [],
        }

    def _reason_over_evidence(
        self,
        context: SharedInvestigationContext,
        hypotheses: List[Hypothesis],
        collected: Dict[str, List[Dict[str, Any]]],
    ) -> Tuple[Dict[str, Any], Dict[str, int]]:
        tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if self.genai_client:
            try:
                rule_intel = self.rule_repo.get_rule(context.alert.rule_id) if context.alert.rule_id else None
                rule_text = rule_intel.model_dump_json() if rule_intel else "No specific rule metadata."
                hyp_text = json.dumps([{"id": h.id, "name": h.name, "description": h.description} for h in hypotheses])
                data_payload = {k: v[:15] for k, v in collected.items()}
                prompt = (
                    f"Alert Context: {context.alert.model_dump_json()}\n"
                    f"Customer Profile: {json.dumps(context.customer.customer_profile, default=str)}\n"
                    f"Rule Playbook: {rule_text}\n"
                    f"Hypotheses to evaluate: {hyp_text}\n"
                    f"Collected BigQuery Evidence:\n{json.dumps(data_payload, default=str)}"
                )
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=INVESTIGATION_REASONING_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                tokens = _extract_usage(resp)
                if resp.text:
                    parsed = json.loads(resp.text)
                    hyp_map = {h.get("id"): h for h in parsed.get("hypotheses", []) if isinstance(h, dict)}
                    for h in hypotheses:
                        if h.id in hyp_map:
                            st = str(hyp_map[h.id].get("status", "INCONCLUSIVE")).upper()
                            if st in ("SUPPORTED", "DISPROVEN", "INCONCLUSIVE"):
                                h.status = st  # type: ignore[assignment]
                            h.finding_summary = str(hyp_map[h.id].get("finding_summary") or "").strip()

                    verdict = str(parsed.get("final_recommendation", "VERIFY")).upper()
                    if verdict not in ("ESCALATE", "VERIFY", "CLEAR"):
                        verdict = "VERIFY"
                    return {
                        "final_recommendation": verdict,
                        "executive_summary": str(parsed.get("executive_summary") or "").strip(),
                        "risk_indicators": self._dedupe_lines(parsed.get("risk_indicators") or []),
                        "supporting_evidence": self._dedupe_lines(parsed.get("supporting_evidence") or []),
                        "contradictory_evidence": self._dedupe_lines(parsed.get("contradictory_evidence") or []),
                        "customer_questions": self._dedupe_lines(parsed.get("customer_questions") or []),
                    }, tokens
            except Exception as e:
                logger.warning(f"LLM investigation reasoning fallback: {e}")

        # Deterministic, non-redundant reasoning fallback
        supporting, risks, contradictory, verdict = self._evaluate_evidence_deterministic(context, collected)
        hyp_keywords = {
            "H_ACCOUNT_TAKEOVER": ("security change", "phone", "email", "password", "out-of-area", "unauthorized"),
            "H_CARD_TESTING": ("declined", "velocity", "probe"),
            "H_VELOCITY_FRAUD": ("declined", "out-of-area", "velocity", "high_risk"),
            "H_FRIENDLY_FRAUD": ("dispute", "rejected"),
            "H_MULE_ACTIVITY": ("third-party", "payer", "mule"),
            "H_AML_SUSPICIOUS_BEHAVIOUR": ("structured cash", "cash repayment", "excess repayment", "aml"),
            "H_REFUND_ABUSE": ("refund", "wire", "excess balance"),
            "H_MERCHANT_COLLUSION": ("high_risk", "compromised", "defrauded"),
        }
        used_summaries = set()
        for h in hypotheses:
            if h.id == "H_LEGITIMATE_BEHAVIOUR":
                if contradictory and not risks:
                    h.status = "SUPPORTED"
                    h.finding_summary = contradictory[0]
                elif len(risks) >= 2:
                    h.status = "DISPROVEN"
                    h.finding_summary = f"Disproven by {len(risks)} independent risk signals across queried tables."
                else:
                    h.status = "INCONCLUSIVE"
                    h.finding_summary = contradictory[0] if contradictory else "No travel notice or advance call log on file."
            else:
                kws = hyp_keywords.get(h.id, ())
                matched_risks = [r for r in risks if any(kw in r.lower() for kw in kws)]
                unused = [r for r in matched_risks if r not in used_summaries]
                if unused:
                    h.status = "SUPPORTED"
                    h.finding_summary = unused[0]
                    used_summaries.add(unused[0])
                elif matched_risks:
                    h.status = "SUPPORTED"
                    h.finding_summary = f"Corroborated under {h.name.lower()} indicators ({len(matched_risks)} signal(s))."
                elif risks:
                    h.status = "INCONCLUSIVE"
                    h.finding_summary = f"No direct {h.name.lower()} artifacts observed in queried records."
                elif contradictory:
                    h.status = "DISPROVEN"
                    h.finding_summary = contradictory[0]
                else:
                    h.status = "INCONCLUSIVE"
                    h.finding_summary = "No supporting indicators found."

        exec_summary = self._build_deterministic_summary(context, verdict, collected, risks, contradictory)
        questions = [
            "Can you confirm whether you authorized the recent anomalous transactions/repayments?",
            "Did you authorize any third party or travel outside your home city during this period?",
        ] if verdict == "VERIFY" else []

        return {
            "final_recommendation": verdict,
            "executive_summary": exec_summary,
            "risk_indicators": risks,
            "supporting_evidence": supporting,
            "contradictory_evidence": contradictory,
            "customer_questions": questions,
        }, tokens

    @staticmethod
    def _dedupe_lines(items: List[Any]) -> List[str]:
        out: List[str] = []
        seen = set()
        for item in items:
            s = str(item).strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
        return out

    @staticmethod
    def _build_deterministic_summary(
        context: SharedInvestigationContext,
        verdict: str,
        collected: Dict[str, List[Dict[str, Any]]],
        risks: List[str],
        contradictory: List[str],
    ) -> str:
        aid = context.alert.alert_id or "this alert"
        cid = context.customer.customer_id or "the customer"
        cname = context.customer.customer_profile.get("full_name")
        cust_label = f"{cid} ({cname})" if cname else cid
        rule_label = f"{context.alert.rule_id} ({context.alert.rule_name})" if context.alert.rule_name else (context.alert.rule_id or "risk policy")

        header = f"Alert {aid} for {cust_label} triggered {rule_label}"
        if context.alert.observed_value is not None and context.alert.threshold_value is not None:
            header += f" (observed {_fmt_inr(context.alert.observed_value)} vs threshold {_fmt_inr(context.alert.threshold_value)})"
        header += "."

        repayments = collected.get("repayments") or []
        txns = collected.get("transactions") or []
        notes = collected.get("notes") or []
        events = collected.get("account_events") or []

        if verdict == "ESCALATE":
            drivers = []
            if repayments:
                drivers.append(f"repayment anomalies across {len(repayments)} record(s)")
            if events:
                drivers.append(f"{len(events)} recent security event(s)")
            if notes:
                drivers.append("corroborating support note flags")
            if txns and not drivers:
                drivers.append(f"anomalous spend across {len(txns)} transaction(s)")
            driver_str = ", ".join(drivers) if drivers else f"{len(risks)} high-risk indicator(s)"
            return f"{header} Cross-table inspection uncovered {driver_str} that align with true-positive fraud/AML patterns, warranting immediate ESCALATION."
        if verdict == "VERIFY":
            return f"{header} Review of {len(txns)} transaction(s) and {len(notes)} support note(s) shows unexplained activity without conclusive fraud or legitimate corroboration; analyst VERIFICATION is recommended."
        mitigating = contradictory[0] if contradictory else "consistent baseline activity"
        return f"{header} Evidence across queried tables confirms legitimate behavior ({mitigating}), supporting a CLEAR verdict."

    def _generate_hypotheses(self, context: SharedInvestigationContext, question: str) -> List[Hypothesis]:
        rule_id = context.alert.rule_id
        rule_intel = self.rule_repo.get_rule(rule_id) if rule_id else None
        matched = self.fraud_kb.match_patterns(question, rule_id=rule_id)
        hyps: List[Hypothesis] = []
        seen = set()

        if rule_intel:
            for ft in rule_intel.fraud_types[:3]:
                pat = self.fraud_kb.get_pattern(ft)
                if pat and pat.id not in seen:
                    seen.add(pat.id)
                    hyps.append(Hypothesis(
                        id=f"H_{pat.id}", name=pat.name, description=pat.description,
                        required_evidence=pat.evidence_collection_strategy, indicators=pat.common_indicators,
                    ))

        for pat in matched:
            if pat.id not in seen and len(hyps) < 3:
                seen.add(pat.id)
                hyps.append(Hypothesis(
                    id=f"H_{pat.id}", name=pat.name, description=pat.description,
                    required_evidence=pat.evidence_collection_strategy, indicators=pat.common_indicators,
                ))

        if not hyps:
            hyps.append(Hypothesis(
                id="H_ACCOUNT_TAKEOVER", name="Account Takeover",
                description="Unauthorized credential/contact change followed by anomalous spend.",
                required_evidence=["Account security events", "Recent transactions"],
            ))

        hyps.append(Hypothesis(
            id="H_LEGITIMATE_BEHAVIOUR", name="Legitimate Customer Behaviour",
            description="Activity reflects normal travel, pre-notified purchases, or seasonal spending.",
            required_evidence=["Customer notes", "Customer baseline"],
        ))
        return hyps

    @staticmethod
    def _evaluate_evidence_deterministic(
        context: SharedInvestigationContext, collected: Dict[str, List[Dict[str, Any]]]
    ) -> Tuple[List[str], List[str], List[str], Literal["ESCALATE", "VERIFY", "CLEAR"]]:
        supporting: List[str] = []
        risks: List[str] = []
        contradictory: List[str] = []

        prof = context.customer.customer_profile
        if context.customer.customer_id and prof:
            parts = [f"Customer {context.customer.customer_id}"]
            if prof.get("full_name"):
                parts[0] += f" ({prof['full_name']})"
            if prof.get("home_city"):
                parts.append(f"home city: {prof['home_city']}")
            if prof.get("credit_limit") is not None:
                parts.append(f"credit limit: {_fmt_inr(prof['credit_limit'])}")
            if prof.get("avg_daily_spend") is not None:
                parts.append(f"baseline daily spend: {_fmt_inr(prof['avg_daily_spend'])}")
            supporting.append(", ".join(parts) + ".")

        monthly = collected.get("monthly_summary") or []
        if monthly:
            latest_m = monthly[0]
            supporting.append(
                f"Monthly Summary ({latest_m.get('month', 'latest')}): spend {_fmt_inr(latest_m.get('total_spend', 0))} "
                f"vs repaid {_fmt_inr(latest_m.get('total_repaid', 0))} "
                f"(cash: {_fmt_inr(latest_m.get('cash_repaid', 0))}, third-party: {_fmt_inr(latest_m.get('repaid_by_others', 0))})."
            )

        txns = collected.get("transactions") or context.transactions.related_transactions
        events = collected.get("account_events") or context.transactions.devices
        notes = collected.get("notes") or context.investigation.previous_analyst_notes
        repayments = collected.get("repayments") or []
        disputes = collected.get("disputes") or []
        merchants = collected.get("merchants") or context.transactions.merchant_info

        if txns:
            total_amt = sum(float(t.get("amount") or 0) for t in txns)
            channels = sorted({str(t.get("channel")) for t in txns if t.get("channel")})
            cities = sorted({str(t.get("txn_city")) for t in txns if t.get("txn_city")})
            merch_names = [str(t.get("merchant_name") or t.get("merchant_id")) for t in txns if t.get("merchant_name") or t.get("merchant_id")]
            supporting.append(
                f"Recent Activity: {len(txns)} transaction(s) totaling {_fmt_inr(total_amt)} "
                f"via {', '.join(channels) or 'N/A'} in {', '.join(cities) or 'N/A'}"
                + (f" ({', '.join(dict.fromkeys(merch_names[:3]))})." if merch_names else ".")
            )
            declined = [t for t in txns if str(t.get("status") or "").upper() == "DECLINED"]
            if len(declined) >= 2:
                risks.append(f"Multiple declined authorizations: {len(declined)} of {len(txns)} transactions were DECLINED.")
            home_city = prof.get("home_city")
            if home_city and len(cities) > 1 and any(c != home_city for c in cities):
                risks.append(f"Out-of-area activity: transactions in {', '.join(cities)} vs home city {home_city}.")
            elif home_city and cities == [home_city]:
                contradictory.append(f"All inspected transactions occurred in home city ({home_city}).")

        if repayments:
            total_rep = sum(float(r.get("amount") or 0) for r in repayments)
            cash_reps = [r for r in repayments if str(r.get("method") or "").upper() == "CASH"]
            cash_amt = sum(float(r.get("amount") or 0) for r in cash_reps)
            payers = list(dict.fromkeys(str(r.get("payer_name")) for r in repayments if r.get("payer_name")))
            supporting.append(
                f"Repayment Profile: {len(repayments)} repayment(s) totaling {_fmt_inr(total_rep)} "
                f"({len(cash_reps)} CASH, {len(repayments) - len(cash_reps)} TRANSFER); payers: {', '.join(payers[:5]) or 'N/A'}."
            )
            if cash_reps:
                cash_vals = ", ".join(_fmt_inr(r.get("amount")) for r in cash_reps[:3])
                structured = [r for r in cash_reps if 40000 <= float(r.get("amount") or 0) < 50000]
                if structured:
                    risks.append(f"Structured CASH deposits: {len(structured)} deposit(s) ({cash_vals}) just below the ₹50,000 reporting threshold.")
                else:
                    risks.append(f"{len(cash_reps)} CASH repayment(s) totaling {_fmt_inr(cash_amt)} ({cash_vals}).")
            cust_name = str(prof.get("full_name") or "").strip().lower()
            third_parties = list(dict.fromkeys(
                str(r.get("payer_name")) for r in repayments
                if r.get("payer_name") and (not cust_name or str(r.get("payer_name")).strip().lower() != cust_name)
            ))
            if third_parties:
                risks.append(f"Third-party repayments funded by {', '.join(third_parties[:5])} instead of the cardholder.")

        if events:
            ev_desc = [f"{e.get('event_type')} ({e.get('event_time', 'N/A')})" for e in events[:3]]
            risks.append(f"Recent account security changes: {', '.join(ev_desc)}.")
        elif (context.alert.rule_id or "").upper() in ("R1", "R2", "R3", "HIGH_VELOCITY_CARD_USAGE", ""):
            contradictory.append("No recent phone, email, address, or password changes recorded.")

        for m in merchants:
            m_label = m.get("merchant_name") or m.get("merchant_id")
            if str(m.get("merchant_type") or "").upper() == "HIGH_RISK":
                risks.append(f"HIGH_RISK merchant interaction: {m_label}.")
            if (m.get("cards_later_defrauded") or 0) > 0:
                risks.append(f"Merchant {m_label} linked to {m.get('cards_later_defrauded')} later defrauded card(s) (CPP).")

        for n in notes:
            nid = n.get("note_id") or "Note"
            ntype = n.get("note_type") or "Support"
            ntext = str(n.get("note_text") or "").strip()
            snippet = ntext[:160] + ("..." if len(ntext) > 160 else "")
            ntext_l = ntext.lower()
            if "travel" in ntext_l or "notified" in ntext_l:
                contradictory.append(f"Note {nid} ({n.get('note_date', 'N/A')}) confirms travel/advance notice: \"{snippet}\"")
            elif any(k in ntext_l for k in ("refund", "wire", "unauthorized", "stolen", "fraud")):
                risks.append(f"Support note {nid} ({n.get('note_date', 'N/A')}) flags refund/wire/fraud concern: \"{snippet}\"")
            else:
                supporting.append(f"Note {nid} ({n.get('note_date', 'N/A')}, {ntype}): \"{snippet}\"")

        if disputes:
            rejected = [d for d in disputes if str(d.get("status") or "").upper() == "REJECTED"]
            supporting.append(f"Disputes ({len(disputes)}): {len(rejected)} REJECTED, {len(disputes) - len(rejected)} other.")
            if rejected:
                risks.append(f"{len(rejected)} prior dispute(s) were REJECTED (friendly fraud indicator).")

        risks = list(dict.fromkeys(risks))
        supporting = list(dict.fromkeys(supporting))
        contradictory = list(dict.fromkeys(contradictory))

        if len(risks) >= 2 or any(k in r.lower() for r in risks for k in ("compromised", "security change", "third-party", "structured cash")):
            verdict: Literal["ESCALATE", "VERIFY", "CLEAR"] = "ESCALATE"
        elif risks:
            verdict = "VERIFY"
        else:
            verdict = "CLEAR"

        return supporting, risks, contradictory, verdict

    def synthesize_query_results(
        self, question: str, sql: str, rows: List[Dict[str, Any]], conversation_context: str = ""
    ) -> Tuple[Dict[str, Any], Dict[str, int]]:
        tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if self.genai_client and rows:
            try:
                prompt = f"Conversation:\n{conversation_context or '(none)'}\nQuestion: {question}\nSQL: {sql}\nRows ({len(rows)}): {json.dumps(rows[:10], default=str)}"
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=SYNTHESIS_PROMPT, response_mime_type="application/json", temperature=0.0
                    ),
                )
                tokens = _extract_usage(resp)
                if resp.text:
                    return json.loads(resp.text), tokens
            except Exception as e:
                logger.debug(f"LLM synthesis fallback: {e}")

        if not rows:
            return {"business_summary": "No matching records were found in BigQuery.", "result_highlights": ["0 records returned"]}, tokens

        first = rows[0]
        highlights = [f"Total records retrieved: {len(rows)}"]
        if "alert_id" in first and "rule_id" in first:
            highlights.extend([f"Latest Alert: {first.get('alert_id')}", f"Rule: {first.get('rule_id')}", f"Status: {first.get('status')}"])
            return {"business_summary": f"Identified {len(rows)} risk alerts matching your criteria.", "result_highlights": highlights}, tokens
        if "customer_id" in first and any(k in first for k in ("full_name", "home_city", "credit_limit")):
            limit = first.get("credit_limit")
            summary = f"Customer {first.get('customer_id')} ({first.get('full_name', 'N/A')}) in {first.get('home_city', 'N/A')} with credit limit ₹{limit:,.2f}." if isinstance(limit, (int, float)) else f"Customer details retrieved for {first.get('customer_id')}."
            return {"business_summary": summary, "result_highlights": highlights}, tokens
        if "total_revenue" in first or "total_spend" in first:
            top_val = first.get("total_revenue") or first.get("total_spend")
            summary = f"Top {len(rows)} customers analyzed. Leader: {first.get('full_name') or first.get('customer_id')} (₹{top_val:,.2f})." if isinstance(top_val, (int, float)) else f"Top {len(rows)} customers analyzed."
            return {"business_summary": summary, "result_highlights": highlights}, tokens
        return {"business_summary": f"Query returned {len(rows)} records.", "result_highlights": highlights}, tokens
