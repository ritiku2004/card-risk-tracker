"""
src/chatbot/context.py
Centralized Context Engine that automatically resolves Alert, Customer, Transaction,
and Historical Investigation context from UI page state and BigQuery data.
"""

import logging
import re
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from src.chatbot.guardrails import PIIMasker
from src.chatbot.knowledge import get_rule_intelligence_repository

logger = logging.getLogger("card_risk.chatbot.context")

PageType = Literal[
    "standalone",
    "alert_details",
    "investigation",
    "customer_profile",
    "transaction_timeline",
    "case_management",
]


class UIContextInput(BaseModel):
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


class SharedInvestigationContext(BaseModel):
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
                f"| Observed={self.alert.observed_value} vs Threshold={self.alert.threshold_value}"
            )
        if self.customer.customer_id:
            prof = self.customer.customer_profile
            lines.append(
                f"Customer: {self.customer.customer_id} | Name={prof.get('full_name', 'N/A')} "
                f"| City={prof.get('home_city', 'N/A')} | CreditLimit={prof.get('credit_limit', 'N/A')} "
                f"| HistoricalRisk={self.customer.historical_risk_rating or 'UNKNOWN'}"
            )
        if self.transactions.related_transactions:
            lines.append(f"Related Transactions: {len(self.transactions.related_transactions)}")
        if self.transactions.geolocation:
            lines.append(f"Observed Cities: {', '.join(self.transactions.geolocation)}")
        if self.existing_risk_signals:
            lines.append(f"Existing Risk Signals: {'; '.join(self.existing_risk_signals[:6])}")
        return "\n".join(lines)


def _safe_id(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_\-]", "", str(val).strip())
    return cleaned or None


class ContextEngine:
    """Builds investigation context from UI state and inline page data only.

    Warehouse data is resolved later by the LLM-generated, safety-validated SQL path.
    """

    def __init__(self, query_runner: Optional[Any] = None):
        self.rule_repo = get_rule_intelligence_repository()

    def build_context(
        self,
        ui_context: Optional[UIContextInput] = None,
        question: str = "",
    ) -> SharedInvestigationContext:
        ctx_input = ui_context or UIContextInput()
        inline = ctx_input.inline_context or {}

        alert_id = _safe_id(ctx_input.alert_id or inline.get("alert_id"))
        customer_id = _safe_id(ctx_input.customer_id or inline.get("customer_id"))
        merchant_id = _safe_id(ctx_input.merchant_id or inline.get("merchant_id"))

        shared = SharedInvestigationContext(
            mode="context_aware" if ctx_input.page_type != "standalone" or bool(alert_id or customer_id or merchant_id or inline) else "standalone",
            page_type=ctx_input.page_type,
        )

        alert = dict(inline.get("alert") or {})
        alert.update({k: v for k, v in inline.items() if k in (
            "alert_id", "alert_type", "rule_id", "rule_name", "alert_timestamp",
            "observed_value", "threshold_value", "risk_score", "current_status", "triggering_ids",
        )})
        rule_id = alert.get("rule_id")
        rule_intel = self.rule_repo.get_rule(rule_id) if rule_id else None
        raw_trig = alert.get("triggering_ids") or []
        trig_list = (
            [x.strip() for x in raw_trig.split(",") if x.strip()] if isinstance(raw_trig, str)
            else [str(x).strip() for x in raw_trig if str(x).strip()] if isinstance(raw_trig, list)
            else []
        )
        shared.alert = AlertContext(
            alert_id=alert_id or alert.get("alert_id"),
            alert_type=alert.get("alert_type") or (rule_intel.rule_name if rule_intel else rule_id),
            rule_id=rule_id,
            rule_name=rule_intel.display_name if rule_intel else alert.get("rule_name"),
            alert_timestamp=str(alert.get("alert_timestamp") or "") or None,
            observed_value=float(alert["observed_value"]) if isinstance(alert.get("observed_value"), (int, float)) else None,
            threshold_value=float(alert["threshold_value"]) if isinstance(alert.get("threshold_value"), (int, float)) else None,
            risk_score=float(alert["risk_score"]) if isinstance(alert.get("risk_score"), (int, float)) else None,
            current_status=alert.get("current_status") or alert.get("status"),
            triggering_ids=trig_list,
        )

        customer_profile = inline.get("customer_profile") if isinstance(inline.get("customer_profile"), dict) else {}
        kyc_info = PIIMasker.mask_record(inline.get("kyc_info")) if isinstance(inline.get("kyc_info"), dict) else {}
        shared.customer = CustomerContext(
            customer_id=customer_id,
            customer_profile=PIIMasker.mask_record(customer_profile),
            kyc_info=kyc_info,
            historical_risk_rating=inline.get("historical_risk_rating"),
        )

        txns = inline.get("transactions") if isinstance(inline.get("transactions"), list) else []
        txns = PIIMasker.mask_rows(txns)
        merchants = inline.get("merchants") if isinstance(inline.get("merchants"), list) else []
        devices = inline.get("devices") if isinstance(inline.get("devices"), list) else []
        geolocation = inline.get("geolocation") if isinstance(inline.get("geolocation"), list) else []
        if not geolocation:
            geolocation = sorted({str(t.get("txn_city")) for t in txns if t.get("txn_city")})

        shared.transactions = TransactionContext(
            related_transactions=txns,
            merchant_info=merchants,
            devices=devices,
            geolocation=[str(v) for v in geolocation],
        )

        investigation = inline.get("investigation") if isinstance(inline.get("investigation"), dict) else {}
        shared.investigation = InvestigationContext(
            previous_analyst_notes=investigation.get("previous_analyst_notes", []),
            previous_alerts=investigation.get("previous_alerts", []),
            resolved_fraud_cases=investigation.get("resolved_fraud_cases", []),
            escalations=investigation.get("escalations", []),
        )
        shared.existing_risk_signals = self._derive_risk_signals(shared)
        return shared

    @staticmethod
    def _derive_risk_signals(shared: SharedInvestigationContext) -> List[str]:
        signals: List[str] = []
        if shared.alert.rule_id:
            signals.append(f"Rule triggered: {shared.alert.rule_id} ({shared.alert.rule_name or 'N/A'})")
        if (
            shared.alert.observed_value is not None
            and shared.alert.threshold_value is not None
            and shared.alert.observed_value >= shared.alert.threshold_value
        ):
            signals.append(f"Threshold breached: observed {shared.alert.observed_value} >= {shared.alert.threshold_value}")
        if shared.transactions.devices:
            ev_types = [str(d.get("event_type")) for d in shared.transactions.devices if d.get("event_type")]
            if ev_types:
                signals.append(f"Recent account security events: {', '.join(ev_types[:3])}")
        for m in shared.transactions.merchant_info:
            if str(m.get("merchant_type") or "").upper() == "HIGH_RISK":
                signals.append(f"High-risk merchant interaction: {m.get('merchant_name') or m.get('merchant_id')}")
        declined = [t for t in shared.transactions.related_transactions if str(t.get("status") or "").upper() == "DECLINED"]
        if len(declined) >= 2:
            signals.append(f"Multiple declined transactions observed ({len(declined)})")
        return list(dict.fromkeys(signals))
