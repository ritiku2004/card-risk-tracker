"""
src/chatbot/reasoning/reasoner.py
Hypothesis generation, evidence evaluation, and executive synthesis reasoning module.
"""

import json
import logging
from typing import Any, Dict, List, Optional, Tuple
from google.genai import types as genai_types

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.knowledge import (
    FraudKnowledgeBase,
    RuleIntelligenceRepository,
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
)

logger = logging.getLogger("card_risk.chatbot.reasoning")

SYNTHESIS_PROMPT = """You are a Senior Fraud Investigation Copilot Analyst.
Given the user's question, executed SQL, and masked BigQuery rows, produce a concise, accurate JSON summary:
{
  "business_summary": "1-2 clear sentences answering the question with key amounts in INR and status/risk context.",
  "result_highlights": ["bullet 1", "bullet 2", "bullet 3"]
}
Never invent records not present in the rows. If zero rows, state that clearly."""


class InvestigationReasoner:
    """Generates investigative hypotheses, evaluates collected evidence, and synthesizes insights."""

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

    def generate_hypotheses(self, context: SharedInvestigationContext, question: str = "") -> List[Dict[str, Any]]:
        """Generates ranked investigative hypotheses based on rule intelligence and fraud KB."""
        rule_id = context.alert.rule_id
        rule_intel = self.rule_repo.get_rule(rule_id) if rule_id else None
        matched_patterns = self.fraud_kb.match_patterns(question, rule_id=rule_id)

        hypotheses: List[Dict[str, Any]] = []
        seen = set()

        if rule_intel:
            for ft in rule_intel.fraud_types[:3]:
                pat = self.fraud_kb.get_pattern(ft)
                if pat and pat.id not in seen:
                    seen.add(pat.id)
                    hypotheses.append(
                        {
                            "id": f"H_{pat.id}",
                            "name": pat.name,
                            "description": pat.description,
                            "required_evidence": pat.evidence_collection_strategy or [
                                "Transaction history",
                                "Account security event history",
                                "Merchant risk history",
                            ],
                            "indicators": pat.common_indicators,
                        }
                    )

        for pat in matched_patterns:
            if pat.id not in seen:
                seen.add(pat.id)
                hypotheses.append(
                    {
                        "id": f"H_{pat.id}",
                        "name": pat.name,
                        "description": pat.description,
                        "required_evidence": pat.evidence_collection_strategy,
                        "indicators": pat.common_indicators,
                    }
                )
                if len(hypotheses) >= 3:
                    break

        if not hypotheses:
            hypotheses.extend(
                [
                    {
                        "id": "H_ACCOUNT_TAKEOVER",
                        "name": "Account Takeover",
                        "description": "Unauthorized access via credential/contact modification followed by anomalous spend.",
                        "required_evidence": ["Account security events", "Recent transactions vs baseline"],
                        "indicators": ["Recent security event", "Unfamiliar merchant or city"],
                    },
                    {
                        "id": "H_CARD_TESTING",
                        "name": "Card Testing / Velocity Anomaly",
                        "description": "High-frequency or probe authorizations testing card validity.",
                        "required_evidence": ["Authorization status counts", "Merchant overlap"],
                        "indicators": ["Multiple declines", "Rapid velocity"],
                    },
                ]
            )

        # Always include benign / legitimate hypothesis for balanced validation
        hypotheses.append(
            {
                "id": "H_LEGITIMATE_BEHAVIOUR",
                "name": "Legitimate Customer Behaviour",
                "description": "Activity reflects normal customer travel, pre-notified high-value spend, or salary-day/seasonal patterns.",
                "required_evidence": ["Customer support & travel notes", "Customer baseline profile"],
                "indicators": ["Prior travel/call note", "Consistent home city / familiar merchants"],
            }
        )
        return hypotheses

    def evaluate_evidence(
        self,
        context: SharedInvestigationContext,
        collected_datasets: Dict[str, List[Dict[str, Any]]],
    ) -> Dict[str, Any]:
        """Evaluates retrieved datasets to classify supporting evidence, risk indicators, and contradictions."""
        supporting: List[str] = []
        risks: List[str] = []
        contradictory: List[str] = []

        txns = collected_datasets.get("transactions") or context.transactions.related_transactions
        events = collected_datasets.get("account_events") or context.transactions.devices
        notes = collected_datasets.get("notes") or context.investigation.previous_analyst_notes
        repayments = collected_datasets.get("repayments") or []
        disputes = collected_datasets.get("disputes") or []
        merchants = collected_datasets.get("merchants") or context.transactions.merchant_info

        # Analyze transactions
        if txns:
            supporting.append(f"Retrieved {len(txns)} transaction record(s) for customer timeline analysis.")
            declined = [t for t in txns if str(t.get("status") or "").upper() == "DECLINED"]
            if len(declined) >= 2:
                risks.append(f"Card testing / velocity signal: {len(declined)} DECLINED transaction(s) detected.")
            cities = {str(t.get("txn_city")) for t in txns if t.get("txn_city")}
            home_city = context.customer.customer_profile.get("home_city")
            if home_city and len(cities) > 1 and any(c != home_city for c in cities):
                risks.append(f"Geographic divergence: transactions observed in {sorted(cities)} vs home city {home_city}.")
            elif home_city and cities == {home_city}:
                contradictory.append(f"All inspected transactions occurred in customer's home city ({home_city}).")

            travel_txns = [
                t for t in txns
                if any(k in str(t.get("category") or "").lower() for k in ("travel", "airline", "hotel", "rail"))
            ]
            if travel_txns:
                contradictory.append(f"Travel bookings found ({len(travel_txns)} travel-category transaction(s)) supporting legitimate travel.")

        # Analyze security events
        if events:
            ev_types = [str(e.get("event_type")) for e in events if e.get("event_type")]
            risks.append(f"Account security modification(s) recorded: {', '.join(ev_types[:4])}.")
        else:
            contradictory.append("No recent account security changes (phone/email/password reset) found.")

        # Analyze merchants & CPP
        for m in merchants:
            if str(m.get("merchant_type") or "").upper() == "HIGH_RISK":
                risks.append(f"HIGH_RISK merchant activity at {m.get('merchant_name') or m.get('merchant_id')}.")
            if (m.get("cards_later_defrauded") or 0) > 0:
                risks.append(
                    f"Common Point of Compromise: {m.get('merchant_name') or m.get('merchant_id')} "
                    f"linked to {m.get('cards_later_defrauded')} later defrauded card(s)."
                )

        # Analyze notes
        if notes:
            supporting.append(f"Reviewed {len(notes)} customer support note(s).")
            for n in notes:
                ntext = str(n.get("note_text") or "").lower()
                ntype = str(n.get("note_type") or "").lower()
                if "travel" in ntype or "travel" in ntext or "notified" in ntext:
                    contradictory.append(f"Support note corroborates customer travel/advance notice ({n.get('note_id')}).")
                if any(k in ntext for k in ("refund", "wire", "unauthorized", "stolen", "fraud")):
                    risks.append(f"Support note flags risk/refund/compromise signal ({n.get('note_id')}).")

        # Analyze repayments (AML / Mule)
        if repayments:
            supporting.append(f"Reviewed {len(repayments)} card repayment record(s).")
            cash_reps = [r for r in repayments if str(r.get("method") or "").upper() == "CASH"]
            if cash_reps:
                risks.append(f"{len(cash_reps)} CASH repayment(s) detected (potential structuring/AML signal).")
            cust_name = str(context.customer.customer_profile.get("full_name") or "").strip().lower()
            third_party = [
                r for r in repayments
                if cust_name and r.get("payer_name") and str(r.get("payer_name")).strip().lower() != cust_name
            ]
            if third_party:
                risks.append(f"Third-party payer mismatch on {len(third_party)} repayment(s) (mule/AML indicator).")

        # Analyze disputes
        if disputes:
            supporting.append(f"Reviewed {len(disputes)} dispute record(s).")
            rejected = [d for d in disputes if str(d.get("status") or "").upper() == "REJECTED"]
            if rejected:
                risks.append(f"{len(rejected)} prior dispute(s) were REJECTED (friendly fraud indicator).")

        # Existing agent red flags if available
        if context.investigation.latest_agent_output:
            dossier = context.investigation.latest_agent_output.get("dossier") or {}
            for rf in dossier.get("red_flags", []):
                if rf not in risks:
                    risks.append(str(rf))

        # Recommendation logic
        if len(risks) >= 2 or any("compromise" in r.lower() or "security modification" in r.lower() or "third-party" in r.lower() for r in risks):
            recommendation = "ESCALATE"
        elif risks and len(contradictory) >= len(risks):
            recommendation = "VERIFY"
        elif risks:
            recommendation = "VERIFY"
        else:
            recommendation = "CLEAR"

        return {
            "supporting_evidence": list(dict.fromkeys(supporting)),
            "risk_indicators": list(dict.fromkeys(risks)),
            "contradictory_evidence": list(dict.fromkeys(contradictory)),
            "recommendation": recommendation,
        }

    def synthesize_query_results(
        self,
        question: str,
        sql: str,
        rows: List[Dict[str, Any]],
        conversation_context: str = "",
    ) -> Tuple[Dict[str, Any], Dict[str, int]]:
        token_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        if self.genai_client and rows:
            try:
                sample = rows[:10]
                prompt = (
                    f"Recent conversation:\n{conversation_context or '(none)'}\n"
                    f"Question: {question}\n"
                    f"SQL: {sql}\n"
                    f"Results (count={len(rows)}): {json.dumps(sample, default=str)}"
                )
                resp = self.genai_client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=SYNTHESIS_PROMPT,
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                usage = getattr(resp, "usage_metadata", None)
                if usage:
                    token_usage["prompt_tokens"] = getattr(usage, "prompt_token_count", 0) or 0
                    token_usage["completion_tokens"] = getattr(usage, "candidates_token_count", 0) or 0
                    token_usage["total_tokens"] = getattr(usage, "total_token_count", 0) or (
                        token_usage["prompt_tokens"] + token_usage["completion_tokens"]
                    )
                if resp.text:
                    return json.loads(resp.text), token_usage
            except Exception as e:
                logger.debug(f"LLM synthesis fallback: {e}")

        return self._deterministic_synthesis(rows), token_usage

    @staticmethod
    def _deterministic_synthesis(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not rows:
            return {
                "business_summary": "No matching records were found in BigQuery for your query criteria.",
                "result_highlights": ["0 records returned", "Verify IDs or date filters"],
            }
        row_count = len(rows)
        first = rows[0]
        highlights = [f"Total records retrieved: {row_count}"]

        if "alert_id" in first and "rule_id" in first:
            highlights.extend(
                [
                    f"Latest Alert: {first.get('alert_id')}",
                    f"Rule Triggered: {first.get('rule_id')}",
                    f"Status: {first.get('status')}",
                ]
            )
            return {
                "business_summary": f"Identified {row_count} risk alerts/policies matching the query criteria.",
                "result_highlights": highlights,
            }

        if "customer_id" in first and any(
            k in first for k in ("full_name", "home_city", "credit_limit", "monthly_income")
        ):
            cid = first.get("customer_id")
            name = first.get("full_name", "N/A")
            city = first.get("home_city", "N/A")
            limit = first.get("credit_limit")
            income = first.get("monthly_income")
            summary = (
                f"Customer {cid} ({name}) is located in {city} with a credit limit of ₹{limit:,.2f}."
                if isinstance(limit, (int, float))
                else f"Customer details retrieved for {cid} ({name})."
            )
            if limit:
                highlights.append(f"Credit Limit: ₹{limit:,.2f}" if isinstance(limit, (int, float)) else f"Credit Limit: {limit}")
            if income:
                highlights.append(f"Monthly Income: ₹{income:,.2f}" if isinstance(income, (int, float)) else f"Monthly Income: {income}")
            if city:
                highlights.append(f"Home City: {city}")
            return {"business_summary": summary, "result_highlights": highlights}

        if "total_revenue" in first or "total_spend" in first:
            top_val = first.get("total_revenue") or first.get("total_spend")
            top_cust = first.get("full_name") or first.get("customer_id")
            summary = (
                f"Top {row_count} customers analyzed. Leading customer is {top_cust} with spend of ₹{top_val:,.2f}."
                if isinstance(top_val, (int, float))
                else "Top customers analyzed by revenue for the period."
            )
            highlights.append(f"Top Performer: {top_cust}")
            if isinstance(top_val, (int, float)):
                highlights.append(f"Highest Spend: ₹{top_val:,.2f}")
            return {"business_summary": summary, "result_highlights": highlights}

        if "churn_dispute_rate_pct" in first:
            rate = first.get("churn_dispute_rate_pct")
            highlights.append(f"Dispute Churn Rate: {rate}%")
            return {
                "business_summary": f"The dispute-driven churn rate is currently {rate}% across active cardholders.",
                "result_highlights": highlights,
            }

        return {
            "business_summary": f"Query returned {row_count} records matching your analysis parameters.",
            "result_highlights": highlights,
        }
