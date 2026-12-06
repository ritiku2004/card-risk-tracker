"""
src/chatbot/investigation.py
Combines Planning, Hypothesis Reasoning, Investigation Confidence,
Plugin-based Evidence Collection, and the 6-Step Autonomous Investigation Engine.
"""

import json
import logging
import math
import re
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
]


def _fmt_inr(val: Any) -> str:
    try:
        num = float(val)
        return f"₹{num:,.2f}" if num % 1 else f"₹{int(num):,}"
    except (TypeError, ValueError):
        return str(val)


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


class ExecutionPlanner:
    """Routes Standalone and Context-Aware requests to investigation, reporting, knowledge, or SQL."""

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

    def plan(self, question: str, context: SharedInvestigationContext) -> ExecutionPlan:
        q = (question or "").strip()
        q_lower = q.lower()
        has_active_entity = bool(context.alert.alert_id or context.customer.customer_id)

        if any(
            kw in q_lower
            for kw in (
                "sar note", "sar notes", "suspicious activity report",
                "weekly fraud report", "weekly report", "executive report",
                "customer report", "fraud report",
            )
        ):
            rtype: Literal["weekly", "executive", "customer", "sar"] = (
                "sar" if ("sar" in q_lower or "suspicious activity" in q_lower)
                else "weekly" if "weekly" in q_lower
                else "executive" if "executive" in q_lower
                else "customer" if ("customer" in q_lower or has_active_entity)
                else "weekly"
            )
            return ExecutionPlan(
                intent="REPORT_GENERATION",
                report_type=rtype,
                steps=[f"Build {rtype} report from BigQuery & context"],
                reasoning=f"Detected {rtype} report generation request.",
            )

        investigation_triggers = (
            "investigat", "suspicious", "red flag", "deep dive", "assess risk",
            "is this fraud", "should we escalate", "escalate or clear", "legitimate",
            "what happened", "hypothes", "summarize this case", "summarize case",
            "summarize this alert", "summarize alert", "explain this alert", "explain alert",
            "analyze this alert", "analyse this alert", "analyze alert", "analyse alert",
            "check this alert", "review this alert", "look into this alert", "look into alert",
            "check this case", "review this case", "analyze this case", "analyse this case",
        )
        if any(t in q_lower for t in investigation_triggers) and (
            has_active_entity or re.search(r"\b(?:ALT[-_][A-Za-z0-9\-_]+|CUST[-_]?\d+|C_?\d{3,5})\b", q, re.IGNORECASE)
        ):
            return self._build_investigation_plan(q, context)

        if not has_active_entity:
            rev_amb = re.search(r"\brevenue\s+(?:for|of)\s+([A-Z]{2,4})\b", q, re.IGNORECASE)
            if rev_amb:
                entity = rev_amb.group(1).upper()
                return ExecutionPlan(
                    intent="CLARIFICATION",
                    is_ambiguous=True,
                    clarification_question=f"'{entity}' could refer to multiple business entities. Please choose:",
                    clarification_options=[
                        {"label": f"Customer {entity}", "value": f"Show revenue for customer {entity}", "description": "Customer cardholder spend"},
                        {"label": f"Merchant {entity}", "value": f"Show revenue for merchant {entity}", "description": "Merchant settlement volume"},
                        {"label": f"Business Unit {entity}", "value": f"Show revenue for business unit {entity}", "description": "Corporate division"},
                    ],
                    reasoning="Ambiguous entity code in standalone mode.",
                )

        has_greeting = any(g in q_lower for g in ("hello", "hi", "hey", "help", "what can you do", "what questions can i ask", "capabilities"))
        has_data_kw = any(k in q_lower for k in ("customer", "revenue", "spend", "transaction", "dispute", "alert", "policy", "purchase", "report"))
        if has_greeting and not has_data_kw and not has_active_entity:
            return ExecutionPlan(
                intent="DIRECT_ANSWER",
                direct_response=(
                    "Hello! I am your Fraud Investigation Copilot. "
                    "Ask me general fraud questions, run analytics queries, generate reports, "
                    "or open an alert to say 'Investigate this alert' or 'Generate SAR notes'."
                ),
                reasoning="Greeting or capability request.",
            )

        if "what is rule" in q_lower or "explain rule" in q_lower:
            for rule in self.rule_repo.list_rules():
                if rule.rule_id.lower() in q_lower or rule.rule_name.lower() in q_lower or rule.display_name.lower() in q_lower:
                    signals = ", ".join(rule.investigation_strategy.get("primary_signals", []))
                    return ExecutionPlan(
                        intent="KNOWLEDGE_EXPLANATION",
                        direct_response=f"**Rule {rule.rule_id} ({rule.display_name})**: {rule.description}\nPrimary Signals: {signals}",
                        reasoning="Rule explanation requested.",
                    )
            summaries = ", ".join(f"{r.rule_id} ({r.display_name})" for r in self.rule_repo.list_rules())
            return ExecutionPlan(
                intent="KNOWLEDGE_EXPLANATION",
                direct_response=f"Monitored fraud rules: {summaries}.",
                reasoning="Rule overview requested.",
            )

        is_case_ref = any(tok in q_lower for tok in ("this alert", "this case", "this customer", "here", "alt-", "cust_", "c_"))
        if any(p in q_lower for p in ("explain ", "what is ", "how do you investigate ")) and not is_case_ref:
            matched = self.fraud_kb.match_patterns(q)
            if matched:
                pat = matched[0]
                indicators = "\n".join(f"• {i}" for i in pat.common_indicators)
                checklist = "\n".join(f"• {c}" for c in pat.investigation_checklist)
                return ExecutionPlan(
                    intent="KNOWLEDGE_EXPLANATION",
                    matched_fraud_patterns=[pat.id],
                    direct_response=f"**{pat.name}**\n{pat.description}\n\n**Common Indicators:**\n{indicators}\n\n**Investigation Checklist:**\n{checklist}",
                    reasoning=f"Fraud Knowledge Base explanation for {pat.name}.",
                )

        if self.genai_client and has_active_entity and not any(
            kw in q_lower for kw in ("show ", "list ", "get ", "select ", "count ", "top ")
        ):
            try:
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=f"Context:\n{context.to_prompt_summary()}\n\nUser message: {q}",
                    config=genai_types.GenerateContentConfig(
                        system_instruction=(
                            "Classify user intent strictly as JSON {\"intent\": \"AUTONOMOUS_INVESTIGATION\" | \"DATABASE_QUERY\"}. "
                            "Choose AUTONOMOUS_INVESTIGATION if the user wants to investigate, evaluate, check, verify, or understand fraud risk for the active alert/case."
                        ),
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                if resp.text and json.loads(resp.text).get("intent") == "AUTONOMOUS_INVESTIGATION":
                    return self._build_investigation_plan(q, context)
            except Exception as e:
                logger.debug(f"Planner LLM routing fallback: {e}")

        return ExecutionPlan(
            intent="DATABASE_QUERY",
            steps=["Resolve schema from schema_context.yaml", "Generate & validate read-only SQL", "Execute & summarize"],
            reasoning="Analytical query requiring BigQuery retrieval.",
        )

    def _build_investigation_plan(self, question: str, context: SharedInvestigationContext) -> ExecutionPlan:
        rule_id = context.alert.rule_id
        patterns = self.fraud_kb.match_patterns(question, rule_id=rule_id)
        return ExecutionPlan(
            intent="AUTONOMOUS_INVESTIGATION",
            matched_rule_id=rule_id,
            matched_fraud_patterns=[p.id for p in patterns],
            steps=[
                "Step 1: Generate investigative hypotheses",
                "Step 2: Select required evidence targets",
                "Step 3: Dynamically generate BigQuery SQL",
                "Step 4: Collect and mask evidence",
                "Step 5: Validate supporting vs contradictory evidence",
                "Step 6: Compute Investigation Confidence & findings",
            ],
            reasoning="Triggered 6-step autonomous investigation workflow.",
        )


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
        # 1. Data coverage & evidence volume (up to 35 pts)
        source_ratio = (non_empty_sources / queries_attempted) if queries_attempted else 0.0
        coverage_pts = round(source_ratio * 20)
        depth_pts = min(15, round(math.log1p(max(0, total_rows_collected)) * 4))
        evidence_score = min(35, coverage_pts + depth_pts)

        # 2. Signal strength & threshold breach severity (up to 35 pts)
        if risk_indicators:
            risk_pts = min(22, len(risk_indicators) * 5 + 2)
            severity_pts = 0
            if observed_value is not None and threshold_value is not None and threshold_value > 0:
                ratio = float(observed_value) / float(threshold_value)
                severity_pts = min(13, max(2, round(ratio * 4)))
            else:
                severity_pts = min(10, len(supporting_evidence) * 2)
            strength_pts = min(35, risk_pts + severity_pts)
        else:
            strength_pts = min(25, len(supporting_evidence) * 4 + len(contradictory_evidence) * 5)

        # 3. Consistency score (up to 25 pts)
        if risk_indicators:
            consistency_score = round(25 * (len(risk_indicators) / (len(risk_indicators) + len(contradictory_evidence))))
        elif contradictory_evidence or supporting_evidence:
            consistency_score = min(25, 10 + len(contradictory_evidence) * 5 + len(supporting_evidence) * 2)
        else:
            consistency_score = 10

        # 4. Penalties for missing data and contradictions
        missing_penalty = min(20, len(missing_sources) * 6)
        if queries_attempted > 0 and queries_succeeded < queries_attempted:
            missing_penalty = min(25, missing_penalty + (queries_attempted - queries_succeeded) * 5)
        contradiction_penalty = min(18, len(contradictory_evidence) * 6) if (risk_indicators and contradictory_evidence) else 0

        raw_score = max(15, min(97, 8 + evidence_score + strength_pts + consistency_score - missing_penalty - contradiction_penalty))
        level: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH" if raw_score >= 75 else ("MEDIUM" if raw_score >= 50 else "LOW")

        parts = [
            f"{len(risk_indicators)} risk indicator(s) across {non_empty_sources}/{max(1, queries_attempted)} data source(s) ({total_rows_collected} rows)"
            if risk_indicators else f"{len(supporting_evidence)} factual record(s) across {non_empty_sources}/{max(1, queries_attempted)} source(s)",
            f"{len(contradictory_evidence)} mitigating/contradictory factor(s)" if contradictory_evidence else "no contradictory signals",
        ]
        if missing_sources:
            parts.append(f"empty sources: {', '.join(missing_sources[:3])}")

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
    final_recommendation: Literal["ESCALATE", "VERIFY", "CLEAR"]
    confidence_level: InvestigationConfidence
    hypotheses_evaluated: List[Hypothesis] = Field(default_factory=list)
    queries_executed: List[EvidenceQueryStep] = Field(default_factory=list)
    reasoning_steps: List[str] = Field(default_factory=list)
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
            EvidenceTarget("account_events", "Retrieve recent account security events (phone, email, password changes)", "H_ACCOUNT_TAKEOVER"),
            EvidenceTarget("notes", "Retrieve customer support notes and travel notices", "H_LEGITIMATE_BEHAVIOUR"),
        ]


class MerchantRiskPlugin(InvestigationPlugin):
    plugin_id = "merchant_risk"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return (context.alert.rule_id or "").upper() in ("R1", "R2", "HIGH_VELOCITY_CARD_USAGE") or "merchant" in question.lower()

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [EvidenceTarget("merchants", "Check merchant risk tier and cards_later_defrauded links", "H_MERCHANT_COLLUSION")]


class DisputeHistoryPlugin(InvestigationPlugin):
    plugin_id = "dispute_history"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return (context.alert.rule_id or "").upper() == "R3" or "dispute" in question.lower()

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [EvidenceTarget("disputes", "Retrieve customer dispute history and outcomes", "H_FRIENDLY_FRAUD")]


class AmlRepaymentPlugin(InvestigationPlugin):
    plugin_id = "aml_repayment"

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return (context.alert.rule_id or "").upper() == "R4" or any(w in question.lower() for w in ("repayment", "aml", "mule", "overpay"))

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [EvidenceTarget("repayments", "Retrieve card repayments, payment method, and payer identity", "H_MULE_ACTIVITY")]


SYNTHESIS_PROMPT = """You are a Fraud Investigation Copilot Analyst.
Given the question, SQL, and masked BigQuery rows, return JSON:
{"business_summary": "1-2 clear sentences with INR amounts and risk context.", "result_highlights": ["bullet 1", "bullet 2"]}"""

INVESTIGATION_NARRATIVE_PROMPT = """You are a Senior Fraud Investigator writing a clear, concise briefing for an analyst.
Given ONLY the verified alert details, collected factual evidence, risk indicators, and contradictory evidence below,
write 2-3 clear sentences explaining:
1. Why the alert fired and what the data actually showed (mention key INR amounts, payers, events, or notes).
2. Why the final recommendation and confidence score make sense.
Return plain text only (no markdown headers or invented facts)."""


class AutonomousInvestigationEngine:
    """Runs the 6-step autonomous fraud investigation and synthesizes clear analyst findings."""

    def __init__(
        self,
        sql_generator: DynamicSQLGenerator,
        query_executor: ReadOnlyQueryExecutor,
        genai_client: Any = None,
        model_name: str = "gemini-2.5-flash",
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
        token_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        # Step 1: Hypotheses
        hypotheses = self._generate_hypotheses(context, question)
        steps.append(f"Step 1 (Hypotheses): Generated {len(hypotheses)} hypotheses: " + ", ".join(h.name for h in hypotheses))

        # Step 2: Evidence targets via plugins
        targets: List[EvidenceTarget] = []
        seen = set()
        for p in self.plugins:
            if p.matches(context, question):
                for t in p.evidence_targets(context):
                    if t.key not in seen:
                        seen.add(t.key)
                        targets.append(t)
        steps.append(f"Step 2 (Evidence Plan): Selected {len(targets)} target(s): " + ", ".join(t.key for t in targets))

        # Steps 3 & 4: Dynamic SQL & Collection
        collected: Dict[str, List[Dict[str, Any]]] = {}
        queries_executed: List[EvidenceQueryStep] = []
        missing: List[str] = []
        succeeded = 0

        for target in targets:
            sql, usage = self.sql_generator.generate_for_evidence(
                target.hypothesis_id, target.goal, context, evidence_key=target.key
            )
            for k in token_totals:
                token_totals[k] += usage.get(k, 0)
            try:
                rows, val, metric = self.query_executor.execute_readonly_query(
                    sql=sql, user_question=f"[{inv_id}] {target.goal}", request_limit=50, mask_pii=True
                )
                collected[target.key] = rows
                succeeded += 1
                if not rows and target.key == "transactions":
                    missing.append(target.key)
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
                queries_executed.append(
                    EvidenceQueryStep(
                        evidence_target=target.key,
                        hypothesis_id=target.hypothesis_id,
                        sql=sql,
                        status="FAILED",
                        error=str(exc),
                    )
                )

        steps.append(f"Steps 3-4 (Dynamic SQL & Collection): Executed {succeeded}/{len(targets)} evidence queries.")

        # Step 5: Concrete evidence extraction & per-hypothesis validation
        supporting, risks, contradictory, verdict = self._evaluate_evidence(context, collected)
        hyp_keywords = {
            "H_ACCOUNT_TAKEOVER": ("security change", "phone", "email", "password", "out-of-area", "unauthorized"),
            "H_CARD_TESTING": ("declined", "velocity", "probe"),
            "H_VELOCITY_FRAUD": ("declined", "out-of-area", "velocity", "high_risk"),
            "H_FRIENDLY_FRAUD": ("dispute", "rejected"),
            "H_MULE_ACTIVITY": ("third-party", "payer", "cash", "mule"),
            "H_AML_SUSPICIOUS_BEHAVIOUR": ("structured cash", "cash repayment", "third-party", "aml"),
            "H_REFUND_ABUSE": ("refund", "wire", "excess balance"),
            "H_MERCHANT_COLLUSION": ("high_risk", "compromised", "defrauded"),
        }
        for h in hypotheses:
            if h.id == "H_LEGITIMATE_BEHAVIOUR":
                if contradictory and not risks:
                    h.status = "SUPPORTED"
                    h.finding_summary = contradictory[0]
                elif len(risks) >= 2:
                    h.status = "DISPROVEN"
                    h.finding_summary = f"Contradicted by {len(risks)} confirmed risk indicator(s)."
                else:
                    h.status = "INCONCLUSIVE"
                    h.finding_summary = contradictory[0] if contradictory else "Insufficient benign corroboration."
            else:
                kws = hyp_keywords.get(h.id, ())
                matched_risks = [r for r in risks if any(kw in r.lower() for kw in kws)] if kws else risks
                if matched_risks:
                    h.status = "SUPPORTED"
                    h.finding_summary = matched_risks[0]
                elif risks:
                    h.status = "INCONCLUSIVE"
                    h.finding_summary = f"No direct {h.name.lower()} indicators observed in queried records."
                elif contradictory:
                    h.status = "DISPROVEN"
                    h.finding_summary = contradictory[0]
                else:
                    h.status = "INCONCLUSIVE"
                    h.finding_summary = "No direct indicators found in queried records."

        steps.append(f"Step 5 (Validation): Verdict={verdict} | Risks={len(risks)} | Mitigating={len(contradictory)}")

        # Step 6: Confidence & Clear Analyst Narrative
        non_empty_sources = sum(1 for rows in collected.values() if rows)
        total_rows_collected = sum(len(rows) for rows in collected.values())
        confidence = ConfidenceCalculator.calculate(
            supporting, risks, contradictory, succeeded, len(targets), missing,
            non_empty_sources=non_empty_sources,
            total_rows_collected=total_rows_collected,
            observed_value=context.alert.observed_value,
            threshold_value=context.alert.threshold_value,
        )
        exec_summary, nar_tokens = self._build_executive_narrative(
            context, verdict, confidence, supporting, risks, contradictory
        )
        for k in token_totals:
            token_totals[k] += nar_tokens.get(k, 0)

        sar_notes = (
            f"SAR Narrative — Alert: {context.alert.alert_id or 'N/A'} | Customer: {context.customer.customer_id or 'N/A'} | "
            f"Rule: {context.alert.rule_id or 'N/A'} | Verdict: {verdict} ({confidence.score}% Investigation Confidence). "
            f"Key Findings: {'; '.join(risks[:4]) or 'None'}. Supporting Facts: {'; '.join(supporting[:3]) or 'Standard baseline'}."
        )
        steps.append(f"Step 6 (Findings): {confidence.label}={confidence.score}% ({confidence.level}). {confidence.reason}")

        findings = InvestigationFindings(
            investigation_id=inv_id,
            alert_id=context.alert.alert_id,
            customer_id=context.customer.customer_id,
            rule_id=context.alert.rule_id,
            executive_summary=exec_summary,
            supporting_evidence=supporting,
            risk_indicators=risks,
            contradictory_evidence=contradictory,
            final_recommendation=verdict,
            confidence_level=confidence,
            hypotheses_evaluated=hypotheses,
            queries_executed=queries_executed,
            reasoning_steps=steps,
            sar_notes=sar_notes,
        )
        return {
            "findings": findings,
            "token_usage": token_totals,
            "collected_rows": [],
        }

    def _build_executive_narrative(
        self,
        context: SharedInvestigationContext,
        verdict: str,
        confidence: InvestigationConfidence,
        supporting: List[str],
        risks: List[str],
        contradictory: List[str],
    ) -> Tuple[str, Dict[str, int]]:
        tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if self.genai_client:
            try:
                prompt = (
                    f"Alert: {context.alert.alert_id} (Rule {context.alert.rule_id}: {context.alert.rule_name})\n"
                    f"Observed: {context.alert.observed_value} vs Threshold: {context.alert.threshold_value}\n"
                    f"Customer: {context.customer.customer_id} {context.customer.customer_profile}\n"
                    f"Verdict: {verdict} | Confidence: {confidence.score}% ({confidence.level})\n"
                    f"Risk Indicators:\n" + "\n".join(f"- {r}" for r in risks) + "\n"
                    f"Supporting Facts:\n" + "\n".join(f"- {s}" for s in supporting) + "\n"
                    f"Mitigating/Contradictory:\n" + "\n".join(f"- {c}" for c in contradictory)
                )
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=INVESTIGATION_NARRATIVE_PROMPT, temperature=0.0
                    ),
                )
                usage = getattr(resp, "usage_metadata", None)
                if usage:
                    tokens["prompt_tokens"] = getattr(usage, "prompt_token_count", 0) or 0
                    tokens["completion_tokens"] = getattr(usage, "candidates_token_count", 0) or 0
                    tokens["total_tokens"] = getattr(usage, "total_token_count", 0) or (
                        tokens["prompt_tokens"] + tokens["completion_tokens"]
                    )
                if resp.text and resp.text.strip():
                    return resp.text.strip(), tokens
            except Exception as e:
                logger.debug(f"LLM narrative fallback: {e}")

        # Deterministic, plain-English analyst story built from actual facts
        aid = context.alert.alert_id or "this alert"
        cid = context.customer.customer_id or "the customer"
        cname = context.customer.customer_profile.get("full_name")
        cust_label = f"{cid} ({cname})" if cname else cid
        rule_label = f"{context.alert.rule_id} ({context.alert.rule_name})" if context.alert.rule_name else (context.alert.rule_id or "risk rule")

        trigger_part = f"Alert {aid} for {cust_label} triggered {rule_label}"
        if context.alert.observed_value is not None and context.alert.threshold_value is not None:
            trigger_part += f" (observed {_fmt_inr(context.alert.observed_value)} vs threshold {_fmt_inr(context.alert.threshold_value)})"
        trigger_part += "."

        key_fact = risks[0] if risks else (supporting[0] if supporting else "Evidence review completed across linked warehouse tables.")
        if len(risks) > 1:
            key_fact = f"{risks[0]} Additionally, {risks[1][0].lower()}{risks[1][1:]}"

        verdict_reason = {
            "ESCALATE": f"Given these corroborating risk signals, the case should be ESCALATED for fraud/AML review ({confidence.score}% {confidence.level} confidence).",
            "VERIFY": f"Because anomalies remain without full corroboration, analyst VERIFICATION with the cardholder is recommended ({confidence.score}% {confidence.level} confidence).",
            "CLEAR": f"Supporting records indicate legitimate customer activity, supporting a CLEAR outcome ({confidence.score}% {confidence.level} confidence).",
        }[verdict]

        return f"{trigger_part} {key_fact} {verdict_reason}", tokens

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
    def _evaluate_evidence(
        context: SharedInvestigationContext, collected: Dict[str, List[Dict[str, Any]]]
    ) -> Tuple[List[str], List[str], List[str], Literal["ESCALATE", "VERIFY", "CLEAR"]]:
        supporting: List[str] = []
        risks: List[str] = []
        contradictory: List[str] = []

        # Concrete Alert & Customer baseline facts
        if context.alert.alert_id and context.alert.observed_value is not None and context.alert.threshold_value is not None:
            supporting.append(
                f"Alert {context.alert.alert_id} breached {context.alert.rule_id or 'rule'} threshold: "
                f"observed {_fmt_inr(context.alert.observed_value)} vs limit {_fmt_inr(context.alert.threshold_value)} "
                f"(date: {context.alert.alert_timestamp or 'N/A'})."
            )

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

        txns = collected.get("transactions") or context.transactions.related_transactions
        events = collected.get("account_events") or context.transactions.devices
        notes = collected.get("notes") or context.investigation.previous_analyst_notes
        repayments = collected.get("repayments") or []
        disputes = collected.get("disputes") or []
        merchants = collected.get("merchants") or context.transactions.merchant_info

        # Concrete Transaction Facts
        if txns:
            total_amt = sum(float(t.get("amount") or 0) for t in txns)
            channels = sorted({str(t.get("channel")) for t in txns if t.get("channel")})
            cities = sorted({str(t.get("txn_city")) for t in txns if t.get("txn_city")})
            merch_names = [str(t.get("merchant_name") or t.get("merchant_id")) for t in txns if t.get("merchant_name") or t.get("merchant_id")]
            supporting.append(
                f"Transactions ({len(txns)}): total {_fmt_inr(total_amt)} across channel(s) {', '.join(channels) or 'N/A'} "
                f"in city/cities {', '.join(cities) or 'N/A'}"
                + (f" (e.g., {', '.join(dict.fromkeys(merch_names[:3]))})." if merch_names else ".")
            )
            declined = [t for t in txns if str(t.get("status") or "").upper() == "DECLINED"]
            if len(declined) >= 2:
                risks.append(f"Multiple declined authorizations: {len(declined)} of {len(txns)} transactions were DECLINED.")
            home_city = prof.get("home_city")
            if home_city and len(cities) > 1 and any(c != home_city for c in cities):
                risks.append(f"Out-of-area activity: transactions in {', '.join(cities)} vs home city {home_city}.")
            elif home_city and cities == [home_city]:
                contradictory.append(f"All inspected transactions occurred in home city ({home_city}).")

        # Concrete Repayment Facts (AML / Mule)
        if repayments:
            total_rep = sum(float(r.get("amount") or 0) for r in repayments)
            cash_reps = [r for r in repayments if str(r.get("method") or "").upper() == "CASH"]
            cash_amt = sum(float(r.get("amount") or 0) for r in cash_reps)
            payers = list(dict.fromkeys(str(r.get("payer_name")) for r in repayments if r.get("payer_name")))
            supporting.append(
                f"Repayments ({len(repayments)}): total {_fmt_inr(total_rep)} "
                f"({len(cash_reps)} CASH totaling {_fmt_inr(cash_amt)}, {len(repayments) - len(cash_reps)} TRANSFER)"
                + (f"; funded by: {', '.join(payers[:5])}." if payers else ".")
            )
            if cash_reps:
                cash_vals = ", ".join(_fmt_inr(r.get("amount")) for r in cash_reps[:3])
                structured = [r for r in cash_reps if 40000 <= float(r.get("amount") or 0) < 50000]
                if structured:
                    risks.append(
                        f"Structured CASH deposits: {len(structured)} deposit(s) ({cash_vals}) just below the ₹50,000 reporting threshold."
                    )
                else:
                    risks.append(f"{len(cash_reps)} CASH repayment(s) totaling {_fmt_inr(cash_amt)} ({cash_vals}).")
            cust_name = str(prof.get("full_name") or "").strip().lower()
            third_parties = list(dict.fromkeys(
                str(r.get("payer_name")) for r in repayments
                if r.get("payer_name") and (not cust_name or str(r.get("payer_name")).strip().lower() != cust_name)
            ))
            if third_parties:
                risks.append(f"Third-party repayments from {', '.join(third_parties[:5])} instead of the cardholder.")

        # Concrete Account Security Event Facts
        if events:
            ev_desc = [f"{e.get('event_type')} ({e.get('event_time', 'N/A')})" for e in events[:3]]
            risks.append(f"Recent account security changes: {', '.join(ev_desc)}.")
        elif (context.alert.rule_id or "").upper() in ("R1", "R2", "R3", "HIGH_VELOCITY_CARD_USAGE", ""):
            contradictory.append("No recent phone, email, address, or password changes recorded.")

        # Concrete Merchant / CPP Facts
        for m in merchants:
            m_label = m.get("merchant_name") or m.get("merchant_id")
            if str(m.get("merchant_type") or "").upper() == "HIGH_RISK":
                risks.append(f"HIGH_RISK merchant interaction: {m_label}.")
            if (m.get("cards_later_defrauded") or 0) > 0:
                risks.append(f"Merchant {m_label} linked to {m.get('cards_later_defrauded')} later defrauded card(s) (CPP).")

        # Concrete Support Notes Facts
        for n in notes:
            nid = n.get("note_id") or "Note"
            ntype = n.get("note_type") or "Support"
            ntext = str(n.get("note_text") or "").strip()
            snippet = ntext[:160] + ("..." if len(ntext) > 160 else "")
            supporting.append(f"Note {nid} ({n.get('note_date', 'N/A')}, {ntype}): \"{snippet}\"")
            ntext_l = ntext.lower()
            if "travel" in ntext_l or "notified" in ntext_l:
                contradictory.append(f"Note {nid} documents customer travel/advance notice.")
            if any(k in ntext_l for k in ("refund", "wire", "unauthorized", "stolen", "fraud")):
                risks.append(f"Support note {nid} mentions refund/wire/unauthorized activity: \"{snippet}\"")

        # Concrete Dispute Facts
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
                usage = getattr(resp, "usage_metadata", None)
                if usage:
                    tokens["prompt_tokens"] = getattr(usage, "prompt_token_count", 0) or 0
                    tokens["completion_tokens"] = getattr(usage, "candidates_token_count", 0) or 0
                    tokens["total_tokens"] = getattr(usage, "total_token_count", 0) or (tokens["prompt_tokens"] + tokens["completion_tokens"])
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
