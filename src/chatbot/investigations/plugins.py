"""
src/chatbot/investigations/plugins.py
Plugin-based Investigation Framework allowing modular fraud investigation strategies
to be registered dynamically without hardcoded rule-specific branches.
"""

from abc import ABC, abstractmethod
from typing import Dict, List, Optional

from src.chatbot.context import SharedInvestigationContext


class EvidenceTarget:
    def __init__(self, key: str, goal: str, hypothesis_id: str):
        self.key = key
        self.goal = goal
        self.hypothesis_id = hypothesis_id


class InvestigationPlugin(ABC):
    """Base interface for pluggable investigation strategies."""

    plugin_id: str = "base"
    supported_fraud_types: List[str] = []

    @abstractmethod
    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        """Return True if this plugin should contribute evidence targets."""

    @abstractmethod
    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        """Return evidence goals to investigate via dynamic SQL."""


class CoreTransactionTimelinePlugin(InvestigationPlugin):
    plugin_id = "core_transaction_timeline"
    supported_fraud_types = ["VELOCITY_FRAUD", "CARD_TESTING", "ACCOUNT_TAKEOVER"]

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        return bool(context.customer.customer_id or context.alert.alert_id)

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [
            EvidenceTarget(
                key="transactions",
                goal="Retrieve recent card transactions, amounts, channels, cities, and authorization status",
                hypothesis_id="H_VELOCITY_FRAUD",
            ),
            EvidenceTarget(
                key="account_events",
                goal="Retrieve recent account security events (phone, email, address, password changes)",
                hypothesis_id="H_ACCOUNT_TAKEOVER",
            ),
            EvidenceTarget(
                key="notes",
                goal="Retrieve customer service call logs and travel notices",
                hypothesis_id="H_LEGITIMATE_BEHAVIOUR",
            ),
        ]


class MerchantCompromisePlugin(InvestigationPlugin):
    plugin_id = "merchant_compromise"
    supported_fraud_types = ["MERCHANT_COLLUSION", "DEVICE_SHARING_FRAUD", "VELOCITY_FRAUD"]

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        rid = (context.alert.rule_id or "").upper()
        q = question.lower()
        return rid in ("R1", "R2", "HIGH_VELOCITY_CARD_USAGE") or "merchant" in q or "skimming" in q

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [
            EvidenceTarget(
                key="merchants",
                goal="Check visited merchant risk tiers and common-point-of-compromise cards_later_defrauded links",
                hypothesis_id="H_MERCHANT_COLLUSION",
            )
        ]


class DisputePatternPlugin(InvestigationPlugin):
    plugin_id = "dispute_pattern"
    supported_fraud_types = ["FRIENDLY_FRAUD", "FIRST_PARTY_FRAUD"]

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        rid = (context.alert.rule_id or "").upper()
        q = question.lower()
        return rid == "R3" or "dispute" in q or "chargeback" in q or "friendly" in q

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [
            EvidenceTarget(
                key="disputes",
                goal="Retrieve customer dispute history, reasons, outcomes (REJECTED/OPEN), and disputed merchants",
                hypothesis_id="H_FRIENDLY_FRAUD",
            )
        ]


class AmlMuleRepaymentPlugin(InvestigationPlugin):
    plugin_id = "aml_mule_repayment"
    supported_fraud_types = ["AML_SUSPICIOUS_BEHAVIOUR", "MULE_ACTIVITY", "REFUND_ABUSE"]

    def matches(self, context: SharedInvestigationContext, question: str = "") -> bool:
        rid = (context.alert.rule_id or "").upper()
        q = question.lower()
        return rid == "R4" or any(k in q for k in ("repayment", "overpay", "aml", "mule", "refund"))

    def evidence_targets(self, context: SharedInvestigationContext) -> List[EvidenceTarget]:
        return [
            EvidenceTarget(
                key="repayments",
                goal="Retrieve card repayments, payment method (CASH vs TRANSFER), and payer_name identity",
                hypothesis_id="H_MULE_ACTIVITY",
            )
        ]


class InvestigationPluginRegistry:
    """Registry managing investigation plugins."""

    def __init__(self, register_defaults: bool = True):
        self._plugins: Dict[str, InvestigationPlugin] = {}
        if register_defaults:
            for plugin in (
                CoreTransactionTimelinePlugin(),
                MerchantCompromisePlugin(),
                DisputePatternPlugin(),
                AmlMuleRepaymentPlugin(),
            ):
                self.register(plugin)

    def register(self, plugin: InvestigationPlugin) -> None:
        self._plugins[plugin.plugin_id] = plugin

    def list_plugins(self) -> List[str]:
        return list(self._plugins.keys())

    def collect_targets(
        self, context: SharedInvestigationContext, question: str = ""
    ) -> List[EvidenceTarget]:
        targets: List[EvidenceTarget] = []
        seen_keys = set()
        for plugin in self._plugins.values():
            if plugin.matches(context, question):
                for t in plugin.evidence_targets(context):
                    if t.key not in seen_keys:
                        seen_keys.add(t.key)
                        targets.append(t)
        return targets
