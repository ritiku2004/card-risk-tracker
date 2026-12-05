"""
src/chatbot/investigation.py
Combines Planning, Hypothesis Reasoning, Investigation Confidence,
Plugin-based Evidence Collection, and the 6-Step Autonomous Investigation Engine.
"""

import json
import logging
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
    ):
        self.fraud_kb = fraud_kb or get_fraud_knowledge_base()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()

    def plan(self, question: str, context: SharedInvestigationContext) -> ExecutionPlan:
        q = (question or "").strip()
        q_lower = q.lower()
        has_active_entity = bool(context.alert.alert_id or context.customer.customer_id)

        # 1. Reports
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

        # 2. Autonomous Investigation
        investigation_triggers = (
            "investigate", "suspicious", "summarize this case", "summarize case",
            "explain this alert", "explain alert", "analyze this alert",
            "assess risk", "what happened here", "hypothes",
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
                    "Step 1: Generate investigative hypotheses",
                    "Step 2: Select required evidence targets",
                    "Step 3: Dynamically generate BigQuery SQL",
                    "Step 4: Collect and mask evidence",
                    "Step 5: Validate supporting vs contradictory evidence",
                    "Step 6: Compute Investigation Confidence & findings",
                ],
                reasoning="Triggered 6-step autonomous investigation workflow.",
            )

        # 3. Standalone ambiguity check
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

        # 4. Knowledge & greetings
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

        # 5. Default: BigQuery SQL Query
        return ExecutionPlan(
            intent="DATABASE_QUERY",
            steps=["Resolve schema from schema_context.yaml", "Generate & validate read-only SQL", "Execute & summarize"],
            reasoning="Analytical query requiring BigQuery retrieval.",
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
    ) -> InvestigationConfidence:
        evidence_count = len(supporting_evidence) + len(risk_indicators)
        evidence_score = min(45, evidence_count * 9 + (round((queries_succeeded / queries_attempted) * 10) if queries_attempted else 0))

        if evidence_count > 0 and not contradictory_evidence:
            consistency_score = 45
        elif evidence_count > len(contradictory_evidence):
            consistency_score = max(15, 40 - len(contradictory_evidence) * 8)
        elif contradictory_evidence and not risk_indicators:
            consistency_score = 35
        else:
            consistency_score = 20

        missing_penalty = min(25, len(missing_sources) * 7)
        contradiction_penalty = min(25, len(contradictory_evidence) * 8) if (risk_indicators and contradictory_evidence) else 0
        raw_score = max(15, min(98, 10 + evidence_score + consistency_score - missing_penalty - contradiction_penalty))
        level: Literal["HIGH", "MEDIUM", "LOW"] = "HIGH" if raw_score >= 75 else ("MEDIUM" if raw_score >= 50 else "LOW")

        parts = [
            f"{len(risk_indicators)} risk indicator(s) and {len(supporting_evidence)} supporting signal(s) collected"
            if risk_indicators else f"{len(supporting_evidence)} corroborating record(s) collected",
            f"{len(contradictory_evidence)} contradictory/benign indicator(s)" if contradictory_evidence else "minimal contradictory indicators",
        ]
        if missing_sources:
            parts.append(f"empty/missing: {', '.join(missing_sources[:3])}")

        return InvestigationConfidence(
            score=raw_score,
            level=level,
            reason="; ".join(parts).capitalize() + ".",
            breakdown=ConfidenceBreakdown(
                evidence_collected_score=evidence_score,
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


# --- Autonomous Investigation Engine & Synthesis ---
SYNTHESIS_PROMPT = """You are a Fraud Investigation Copilot Analyst.
Given the question, SQL, and masked BigQuery rows, return JSON:
{"business_summary": "1-2 clear sentences with INR amounts and risk context.", "result_highlights": ["bullet 1", "bullet 2"]}"""


class AutonomousInvestigationEngine:
    """Runs the 6-step autonomous fraud investigation and synthesizes query results."""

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
            sql, usage = self.sql_generator.generate_for_evidence(target.hypothesis_id, target.goal, context)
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
                        sample_rows=rows[:5],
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

        # Step 5: Validate hypotheses
        supporting, risks, contradictory, recommendation = self._evaluate_evidence(context, collected)
        for h in hypotheses:
            if h.id == "H_LEGITIMATE_BEHAVIOUR":
                h.status = "SUPPORTED" if (contradictory and not risks) else ("DISPROVEN" if len(risks) >= 2 else "INCONCLUSIVE")
            else:
                h.status = "SUPPORTED" if risks else ("DISPROVEN" if contradictory else "INCONCLUSIVE")
        steps.append(f"Step 5 (Validation): Verdict={recommendation} | Risks={len(risks)} | Contradictory={len(contradictory)}")

        # Step 6: Confidence & Findings
        confidence = ConfidenceCalculator.calculate(supporting, risks, contradictory, succeeded, len(targets), missing)
        rule_intel = self.rule_repo.get_rule(context.alert.rule_id) if context.alert.rule_id else None
        narrative_hint = rule_intel.root_cause_explanations.get(recommendation.lower(), "") if rule_intel else ""

        exec_summary = (
            f"Autonomous investigation of {context.alert.alert_id or 'subject activity'} "
            f"(Customer: {context.customer.customer_id or 'N/A'}, Rule: {context.alert.rule_id or 'N/A'}) "
            f"recommends {recommendation} with {confidence.score}% Investigation Confidence ({confidence.level}). "
            f"{narrative_hint}"
        ).strip()

        sar_notes = (
            f"SAR Narrative — Alert: {context.alert.alert_id or 'N/A'} | Customer: {context.customer.customer_id or 'N/A'} | "
            f"Rule: {context.alert.rule_id or 'N/A'} | Verdict: {recommendation} ({confidence.score}% Investigation Confidence). "
            f"Risks: {'; '.join(risks[:4]) or 'None'}. Supporting: {'; '.join(supporting[:3]) or 'Standard baseline'}."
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
            final_recommendation=recommendation,
            confidence_level=confidence,
            hypotheses_evaluated=hypotheses,
            queries_executed=queries_executed,
            reasoning_steps=steps,
            sar_notes=sar_notes,
        )
        return {
            "findings": findings,
            "token_usage": token_totals,
            "collected_rows": [r for rows in collected.values() for r in rows[:5]],
        }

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

        txns = collected.get("transactions") or context.transactions.related_transactions
        events = collected.get("account_events") or context.transactions.devices
        notes = collected.get("notes") or context.investigation.previous_analyst_notes
        repayments = collected.get("repayments") or []
        disputes = collected.get("disputes") or []
        merchants = collected.get("merchants") or context.transactions.merchant_info

        if txns:
            supporting.append(f"Retrieved {len(txns)} transaction record(s).")
            declined = [t for t in txns if str(t.get("status") or "").upper() == "DECLINED"]
            if len(declined) >= 2:
                risks.append(f"Card testing / velocity signal: {len(declined)} DECLINED transactions.")
            cities = {str(t.get("txn_city")) for t in txns if t.get("txn_city")}
            home_city = context.customer.customer_profile.get("home_city")
            if home_city and len(cities) > 1 and any(c != home_city for c in cities):
                risks.append(f"Geographic divergence: {sorted(cities)} vs home city {home_city}.")
            elif home_city and cities == {home_city}:
                contradictory.append(f"All transactions occurred in home city ({home_city}).")

        if events:
            ev_types = [str(e.get("event_type")) for e in events if e.get("event_type")]
            risks.append(f"Account security modification(s): {', '.join(ev_types[:4])}.")
        else:
            contradictory.append("No recent account security changes recorded.")

        for m in merchants:
            if str(m.get("merchant_type") or "").upper() == "HIGH_RISK":
                risks.append(f"HIGH_RISK merchant: {m.get('merchant_name') or m.get('merchant_id')}.")
            if (m.get("cards_later_defrauded") or 0) > 0:
                risks.append(f"Compromised merchant link ({m.get('cards_later_defrauded')} later defrauded cards).")

        for n in notes:
            ntext = str(n.get("note_text") or "").lower()
            if "travel" in ntext or "notified" in ntext:
                contradictory.append(f"Support note corroborates travel/advance notice ({n.get('note_id')}).")
            if any(k in ntext for k in ("refund", "wire", "unauthorized", "stolen", "fraud")):
                risks.append(f"Support note flags risk/refund signal ({n.get('note_id')}).")

        if repayments:
            supporting.append(f"Reviewed {len(repayments)} repayment record(s).")
            if any(str(r.get("method") or "").upper() == "CASH" for r in repayments):
                risks.append("CASH repayment(s) detected (potential structuring/AML signal).")
            cust_name = str(context.customer.customer_profile.get("full_name") or "").strip().lower()
            if cust_name and any(r.get("payer_name") and str(r.get("payer_name")).strip().lower() != cust_name for r in repayments):
                risks.append("Third-party payer mismatch on repayments (mule/AML indicator).")

        if disputes:
            supporting.append(f"Reviewed {len(disputes)} dispute record(s).")
            if any(str(d.get("status") or "").upper() == "REJECTED" for d in disputes):
                risks.append("Prior REJECTED dispute(s) found (friendly fraud indicator).")

        if context.investigation.latest_agent_output:
            for rf in (context.investigation.latest_agent_output.get("dossier") or {}).get("red_flags", []):
                risks.append(str(rf))

        risks = list(dict.fromkeys(risks))
        supporting = list(dict.fromkeys(supporting))
        contradictory = list(dict.fromkeys(contradictory))

        if len(risks) >= 2 or any(k in r.lower() for r in risks for k in ("compromised", "security modification", "third-party")):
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
