"""
src/chatbot/investigations/engine.py
Autonomous 6-Step Fraud Investigation Engine:
Step 1: Generate hypotheses
Step 2: Determine required evidence (via plugin framework)
Step 3: Dynamically generate BigQuery SQL
Step 4: Collect evidence safely (read-only + RBAC + PII masked)
Step 5: Validate hypotheses against supporting & contradictory evidence
Step 6: Produce explainable findings & Investigation Confidence
"""

import logging
from typing import Any, Dict, List, Optional
from uuid import uuid4

from src.chatbot.analytics import ReadOnlyQueryExecutor
from src.chatbot.context import SharedInvestigationContext
from src.chatbot.guardrails import GuardrailsManager, UserPrincipal
from src.chatbot.knowledge import RuleIntelligenceRepository, get_rule_intelligence_repository
from src.chatbot.query_generation import DynamicSQLGenerator
from src.chatbot.reasoning import ConfidenceCalculator, InvestigationReasoner
from .models import EvidenceQueryStep, Hypothesis, InvestigationFindings
from .plugins import InvestigationPluginRegistry

logger = logging.getLogger("card_risk.chatbot.investigations")


class AutonomousInvestigationEngine:
    """Conducts autonomous, schema-driven, plugin-extensible fraud investigations."""

    def __init__(
        self,
        sql_generator: DynamicSQLGenerator,
        query_executor: ReadOnlyQueryExecutor,
        reasoner: Optional[InvestigationReasoner] = None,
        plugin_registry: Optional[InvestigationPluginRegistry] = None,
        guardrails: Optional[GuardrailsManager] = None,
        rule_repo: Optional[RuleIntelligenceRepository] = None,
    ):
        self.sql_generator = sql_generator
        self.query_executor = query_executor
        self.reasoner = reasoner or InvestigationReasoner()
        self.plugins = plugin_registry or InvestigationPluginRegistry()
        self.guardrails = guardrails or GuardrailsManager()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()

    def investigate(
        self,
        context: SharedInvestigationContext,
        question: str = "Investigate this alert",
        principal: Optional[UserPrincipal] = None,
    ) -> Dict[str, Any]:
        inv_id = f"INV-{uuid4().hex[:10]}"
        reasoning_steps: List[str] = []
        token_totals = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        allowed_tables = self.guardrails.allowed_tables(principal) if principal else None

        # Step 1: Generate hypotheses
        raw_hypotheses = self.reasoner.generate_hypotheses(context, question)
        hypotheses = [Hypothesis(**h) for h in raw_hypotheses]
        reasoning_steps.append(
            f"Step 1 (Hypotheses): Generated {len(hypotheses)} hypotheses: "
            + ", ".join(h.name for h in hypotheses)
        )

        # Step 2: Determine required evidence via plugin registry
        targets = self.plugins.collect_targets(context, question)
        reasoning_steps.append(
            f"Step 2 (Evidence Plan): Selected {len(targets)} evidence target(s): "
            + ", ".join(t.key for t in targets)
        )

        # Step 3 & Step 4: Dynamically generate SQL and collect evidence
        collected_datasets: Dict[str, List[Dict[str, Any]]] = {}
        queries_executed: List[EvidenceQueryStep] = []
        missing_sources: List[str] = []
        queries_succeeded = 0

        for target in targets:
            sql, usage = self.sql_generator.generate_for_evidence(
                hypothesis_name=target.hypothesis_id,
                evidence_goal=target.goal,
                context=context,
                allowed_tables=allowed_tables,
            )
            for k in token_totals:
                token_totals[k] += usage.get(k, 0)

            try:
                rows, val, metric = self.query_executor.execute_readonly_query(
                    sql=sql,
                    user_question=f"[{inv_id}] {target.goal}",
                    request_limit=50,
                    principal=principal,
                    mask_pii=True,
                )
                collected_datasets[target.key] = rows
                queries_succeeded += 1
                if not rows and target.key == "transactions":
                    missing_sources.append(target.key)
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
                missing_sources.append(target.key)
                queries_executed.append(
                    EvidenceQueryStep(
                        evidence_target=target.key,
                        hypothesis_id=target.hypothesis_id,
                        sql=sql,
                        status="FAILED",
                        rows_returned=0,
                        error=str(exc),
                    )
                )

        reasoning_steps.append(
            f"Steps 3-4 (Dynamic SQL & Collection): Executed {queries_succeeded}/{len(targets)} evidence queries."
        )

        # Step 5: Validate hypotheses & evaluate collected evidence
        eval_out = self.reasoner.evaluate_evidence(context, collected_datasets)
        supporting = eval_out["supporting_evidence"]
        risks = eval_out["risk_indicators"]
        contradictory = eval_out["contradictory_evidence"]
        recommendation = eval_out["recommendation"]

        for h in hypotheses:
            if h.id == "H_LEGITIMATE_BEHAVIOUR":
                h.status = "SUPPORTED" if (contradictory and not risks) else ("DISPROVEN" if len(risks) >= 2 else "INCONCLUSIVE")
            else:
                h.status = "SUPPORTED" if risks else ("DISPROVEN" if contradictory else "INCONCLUSIVE")

        reasoning_steps.append(
            f"Step 5 (Hypothesis Validation): Verdict={recommendation} | "
            f"RiskIndicators={len(risks)} | Contradictory={len(contradictory)}"
        )

        # Step 6: Compute Investigation Confidence & synthesize final findings
        confidence = ConfidenceCalculator.calculate(
            supporting_evidence=supporting,
            risk_indicators=risks,
            contradictory_evidence=contradictory,
            queries_succeeded=queries_succeeded,
            queries_attempted=len(targets),
            missing_sources=missing_sources,
        )

        rule_intel = self.rule_repo.get_rule(context.alert.rule_id) if context.alert.rule_id else None
        narrative_hint = ""
        if rule_intel:
            narrative_hint = rule_intel.root_cause_explanations.get(recommendation.lower(), "")

        alert_label = context.alert.alert_id or "the subject activity"
        cust_label = context.customer.customer_id or "the customer"
        exec_summary = (
            f"Autonomous investigation of {alert_label} (Customer: {cust_label}, "
            f"Rule: {context.alert.rule_id or 'N/A'}) recommends {recommendation} "
            f"with {confidence.score}% {confidence.label} ({confidence.level}). "
            f"{narrative_hint}".strip()
        )
        sar_notes = self._draft_sar_notes(context, recommendation, confidence.score, risks, supporting)
        reasoning_steps.append(
            f"Step 6 (Findings): {confidence.label}={confidence.score}% ({confidence.level}). {confidence.reason}"
        )

        findings = InvestigationFindings(
            investigation_id=inv_id,
            alert_id=context.alert.alert_id,
            customer_id=context.customer.customer_id,
            rule_id=context.alert.rule_id,
            executive_summary=exec_summary,
            supporting_evidence=supporting,
            risk_indicators=risks,
            contradictory_evidence=contradictory,
            final_recommendation=recommendation,  # type: ignore[arg-type]
            confidence_level=confidence,
            hypotheses_evaluated=hypotheses,
            queries_executed=queries_executed,
            reasoning_steps=reasoning_steps,
            sar_notes=sar_notes,
        )

        return {
            "findings": findings,
            "token_usage": token_totals,
            "collected_rows": [r for rows in collected_datasets.values() for r in rows[:5]],
        }

    @staticmethod
    def _draft_sar_notes(
        context: SharedInvestigationContext,
        recommendation: str,
        confidence_score: int,
        risks: List[str],
        supporting: List[str],
    ) -> str:
        risk_bullets = "; ".join(risks[:4]) if risks else "None identified"
        supp_bullets = "; ".join(supporting[:3]) if supporting else "Standard profile records"
        return (
            f"SAR / Case Narrative — Alert: {context.alert.alert_id or 'N/A'} | "
            f"Customer: {context.customer.customer_id or 'N/A'} | Rule: {context.alert.rule_id or 'N/A'} | "
            f"Recommendation: {recommendation} ({confidence_score}% Investigation Confidence). "
            f"Key Risk Indicators: {risk_bullets}. Supporting Evidence: {supp_bullets}."
        )
