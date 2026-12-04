"""
src/chatbot/context/models.py
Shared Context Layer data contracts decoupling the Copilot from Fraud Investigation Agents.
"""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

PageType = Literal[
    "standalone",
    "alert_details",
    "investigation",
    "customer_profile",
    "transaction_timeline",
    "case_management",
]


class UIContextInput(BaseModel):
    """Context automatically captured by the UI when the analyst is viewing a screen."""

    page_type: PageType = "standalone"
    alert_id: Optional[str] = None
    customer_id: Optional[str] = None
    merchant_id: Optional[str] = None
    txn_id: Optional[str] = None
    case_id: Optional[str] = None
    rule_id: Optional[str] = None
    inline_context: Dict[str, Any] = Field(default_factory=dict)


class AlertContext(BaseModel):
    alert_id: Optional[str] = None
    alert_type: Optional[str] = None
    rule_id: Optional[str] = None
    rule_name: Optional[str] = None
    alert_timestamp: Optional[str] = None
    observed_value: Optional[float] = None
    threshold_value: Optional[float] = None
    risk_score: Optional[float] = None
    current_status: Optional[str] = None
    triggering_ids: List[str] = Field(default_factory=list)


class CustomerContext(BaseModel):
    customer_id: Optional[str] = None
    customer_profile: Dict[str, Any] = Field(default_factory=dict)
    kyc_info: Dict[str, Any] = Field(default_factory=dict)
    historical_risk_rating: Optional[str] = None


class TransactionContext(BaseModel):
    related_transactions: List[Dict[str, Any]] = Field(default_factory=list)
    merchant_info: List[Dict[str, Any]] = Field(default_factory=list)
    devices: List[Dict[str, Any]] = Field(default_factory=list)
    geolocation: List[str] = Field(default_factory=list)


class InvestigationContext(BaseModel):
    previous_analyst_notes: List[Dict[str, Any]] = Field(default_factory=list)
    previous_alerts: List[Dict[str, Any]] = Field(default_factory=list)
    resolved_fraud_cases: List[Dict[str, Any]] = Field(default_factory=list)
    escalations: List[Dict[str, Any]] = Field(default_factory=list)
    latest_agent_output: Optional[Dict[str, Any]] = None


class SharedInvestigationContext(BaseModel):
    """Unified Shared Context consumed by the Copilot without depending on agent internals."""

    mode: Literal["standalone", "context_aware"] = "standalone"
    page_type: PageType = "standalone"
    alert: AlertContext = Field(default_factory=AlertContext)
    customer: CustomerContext = Field(default_factory=CustomerContext)
    transactions: TransactionContext = Field(default_factory=TransactionContext)
    investigation: InvestigationContext = Field(default_factory=InvestigationContext)
    existing_risk_signals: List[str] = Field(default_factory=list)
    context_sources: List[str] = Field(default_factory=list)

    def to_prompt_summary(self) -> str:
        if self.mode == "standalone" and not self.alert.alert_id and not self.customer.customer_id:
            return "Mode: STANDALONE (no active page entity selected)."

        lines = [f"Mode: CONTEXT_AWARE (Page: {self.page_type})"]
        if self.alert.alert_id:
            lines.append(
                f"Alert: {self.alert.alert_id} | Rule: {self.alert.rule_id or 'N/A'} "
                f"({self.alert.rule_name or 'N/A'}) | Status: {self.alert.current_status or 'N/A'} "
                f"| Observed={self.alert.observed_value} vs Threshold={self.alert.threshold_value} "
                f"| Date={self.alert.alert_timestamp or 'N/A'}"
            )
        if self.customer.customer_id:
            prof = self.customer.customer_profile
            lines.append(
                f"Customer: {self.customer.customer_id} | Name={prof.get('full_name', 'N/A')} "
                f"| City={prof.get('home_city', 'N/A')} | CreditLimit={prof.get('credit_limit', 'N/A')} "
                f"| AvgDailySpend={prof.get('avg_daily_spend', 'N/A')} "
                f"| HistoricalRisk={self.customer.historical_risk_rating or 'UNKNOWN'}"
            )
        if self.transactions.related_transactions:
            lines.append(f"Related Transactions Loaded: {len(self.transactions.related_transactions)}")
        if self.transactions.merchant_info:
            names = [str(m.get("merchant_name") or m.get("merchant_id")) for m in self.transactions.merchant_info[:5]]
            lines.append(f"Merchants: {', '.join(names)}")
        if self.transactions.geolocation:
            lines.append(f"Observed Cities/Geolocation: {', '.join(self.transactions.geolocation)}")
        if self.investigation.previous_analyst_notes:
            lines.append(f"Previous Notes Count: {len(self.investigation.previous_analyst_notes)}")
        if self.investigation.previous_alerts:
            lines.append(f"Prior Alerts Count: {len(self.investigation.previous_alerts)}")
        if self.investigation.latest_agent_output:
            verdict = self.investigation.latest_agent_output.get("recommendation", "N/A")
            conf = self.investigation.latest_agent_output.get("confidence", "N/A")
            lines.append(f"Existing Investigation Agent Verdict: {verdict} (Confidence: {conf})")
        if self.existing_risk_signals:
            lines.append(f"Existing Risk Signals: {'; '.join(self.existing_risk_signals[:6])}")
        return "\n".join(lines)
