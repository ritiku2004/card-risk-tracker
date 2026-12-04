"""
src/chatbot/context/engine.py
Centralized Context Engine that automatically enriches Copilot interactions with
Alert, Customer, Transaction, and Historical Investigation context from UI state
and read-only data queries while enforcing PII masking.
"""

import json
import logging
import re
from typing import Any, Callable, Dict, List, Optional

from src.chatbot.guardrails import GuardrailsManager
from src.chatbot.knowledge import get_rule_intelligence_repository
from .models import (
    AlertContext,
    CustomerContext,
    InvestigationContext,
    SharedInvestigationContext,
    TransactionContext,
    UIContextInput,
)

logger = logging.getLogger("card_risk.chatbot.context")

QueryRunnerFn = Callable[[str], List[Dict[str, Any]]]


def _safe_id(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9_\-]", "", str(val).strip())
    return cleaned or None


class ContextEngine:
    """
    Centralized Context Engine.
    Builds SharedInvestigationContext from UI page context and read-only data lookups,
    decoupled from internal fraud investigation agent implementations.
    """

    def __init__(
        self,
        query_runner: Optional[QueryRunnerFn] = None,
        guardrails: Optional[GuardrailsManager] = None,
    ):
        self._query_runner = query_runner
        self.guardrails = guardrails or GuardrailsManager()
        self.rule_repo = get_rule_intelligence_repository()

    def set_query_runner(self, query_runner: QueryRunnerFn) -> None:
        self._query_runner = query_runner

    def _run_safe(self, sql: str) -> List[Dict[str, Any]]:
        if not self._query_runner:
            return []
        try:
            return self._query_runner(sql) or []
        except Exception as e:
            logger.debug(f"Context lookup skipped/failed: {e}")
            return []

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

        # Extract IDs mentioned explicitly in the question if not provided by UI
        if not alert_id:
            m = re.search(r"\b(ALT[-_][A-Za-z0-9\-_]+)\b", question, re.IGNORECASE)
            if m:
                alert_id = _safe_id(m.group(1).upper())
        if not customer_id:
            m = re.search(r"\b(CUST[-_]?\d+|C_?\d{3,5})\b", question, re.IGNORECASE)
            if m:
                customer_id = _safe_id(m.group(1).upper())

        is_context_aware = ctx_input.page_type != "standalone" or bool(alert_id or customer_id or inline)
        shared = SharedInvestigationContext(
            mode="context_aware" if is_context_aware else "standalone",
            page_type=ctx_input.page_type,
        )

        # 1. Alert Context
        if alert_id or inline.get("rule_id"):
            shared.alert = self._load_alert_context(alert_id, inline, shared.context_sources)
            if not customer_id and inline.get("customer_id"):
                customer_id = _safe_id(inline.get("customer_id"))
            if not customer_id and shared.alert.alert_id:
                # Try resolving customer_id from alert lookup
                rows = self._run_safe(
                    f"SELECT customer_id FROM `card_gold.alerts` WHERE alert_id = '{shared.alert.alert_id}' LIMIT 1"
                )
                if rows and rows[0].get("customer_id"):
                    customer_id = _safe_id(str(rows[0]["customer_id"]))

        # 2. Customer Context
        if customer_id:
            shared.customer = self._load_customer_context(customer_id, inline, shared.context_sources)

        # 3. Transaction, Merchant, Device & Geolocation Context
        if customer_id or merchant_id or shared.alert.triggering_ids:
            shared.transactions = self._load_transaction_context(
                customer_id=customer_id,
                merchant_id=merchant_id,
                triggering_ids=shared.alert.triggering_ids,
                inline=inline,
                sources=shared.context_sources,
            )

        # 4. Investigation History & Existing Agent Outputs
        if alert_id or customer_id or inline.get("latest_run"):
            shared.investigation = self._load_investigation_context(
                alert_id=alert_id,
                customer_id=customer_id,
                inline=inline,
                sources=shared.context_sources,
            )

        # 5. Aggregate Risk Signals
        shared.existing_risk_signals = self._derive_risk_signals(shared)
        return shared

    def _load_alert_context(
        self,
        alert_id: Optional[str],
        inline: Dict[str, Any],
        sources: List[str],
    ) -> AlertContext:
        alert_row: Dict[str, Any] = {}
        if alert_id and not inline.get("rule_id"):
            rows = self._run_safe(
                f"SELECT alert_id, customer_id, rule_id, CAST(alert_date AS STRING) AS alert_date, "
                f"observed_value, threshold_value, triggering_ids, status "
                f"FROM `card_gold.alerts` WHERE alert_id = '{alert_id}' LIMIT 1"
            )
            if rows:
                alert_row = rows[0]
                sources.append("card_gold.alerts")

        merged = {**alert_row, **inline}
        rule_id = merged.get("rule_id")
        rule_intel = self.rule_repo.get_rule(rule_id) if rule_id else None
        raw_trig = merged.get("triggering_ids") or []
        if isinstance(raw_trig, str):
            trig_list = [x.strip() for x in raw_trig.split(",") if x.strip()]
        elif isinstance(raw_trig, list):
            trig_list = [str(x).strip() for x in raw_trig if str(x).strip()]
        else:
            trig_list = []

        obs = merged.get("observed_value")
        thr = merged.get("threshold_value")
        risk_score = merged.get("risk_score")
        if risk_score is None and isinstance(obs, (int, float)) and isinstance(thr, (int, float)) and thr > 0:
            risk_score = round(min(100.0, (float(obs) / float(thr)) * 50.0), 1)

        if inline and not alert_row:
            sources.append("ui_inline_context")

        return AlertContext(
            alert_id=alert_id or merged.get("alert_id"),
            alert_type=merged.get("alert_type") or (rule_intel.rule_name if rule_intel else rule_id),
            rule_id=rule_id,
            rule_name=rule_intel.display_name if rule_intel else merged.get("rule_name"),
            alert_timestamp=str(merged.get("alert_date") or merged.get("alert_timestamp") or "") or None,
            observed_value=float(obs) if isinstance(obs, (int, float)) else None,
            threshold_value=float(thr) if isinstance(thr, (int, float)) else None,
            risk_score=float(risk_score) if isinstance(risk_score, (int, float)) else None,
            current_status=merged.get("status") or merged.get("current_status"),
            triggering_ids=trig_list,
        )

    def _load_customer_context(
        self,
        customer_id: str,
        inline: Dict[str, Any],
        sources: List[str],
    ) -> CustomerContext:
        cust_rows = self._run_safe(
            f"SELECT customer_id, full_name, home_city, occupation, monthly_income, credit_limit, "
            f"CAST(customer_since AS STRING) AS customer_since "
            f"FROM `card_silver.customers` WHERE customer_id = '{customer_id}' LIMIT 1"
        )
        prof_rows = self._run_safe(
            f"SELECT avg_daily_spend, cities_used, categories_used "
            f"FROM `card_gold.customer_profile` WHERE customer_id = '{customer_id}' LIMIT 1"
        )
        kyc_rows = self._run_safe(
            f"SELECT date_of_birth, phone, email, address, pincode, pan_number "
            f"FROM `card_silver.customer_contact` WHERE customer_id = '{customer_id}' LIMIT 1"
        )

        profile: Dict[str, Any] = {}
        if cust_rows:
            profile.update(cust_rows[0])
            sources.append("card_silver.customers")
        if prof_rows:
            profile.update(prof_rows[0])
            sources.append("card_gold.customer_profile")
        if isinstance(inline.get("customer_profile"), dict):
            profile.update(inline["customer_profile"])

        kyc_info: Dict[str, Any] = {}
        if kyc_rows:
            kyc_info = self.guardrails.mask_record(kyc_rows[0])
            sources.append("card_silver.customer_contact")

        profile = self.guardrails.mask_record(profile)

        # Derive historical risk rating from disputes/prior alerts if present
        risk_rating = inline.get("historical_risk_rating")
        if not risk_rating:
            dispute_rows = self._run_safe(
                f"SELECT COUNT(*) AS cnt FROM `card_silver.disputes` WHERE customer_id = '{customer_id}' LIMIT 1"
            )
            cnt = dispute_rows[0].get("cnt", 0) if dispute_rows else 0
            risk_rating = "HIGH" if cnt >= 2 else ("MEDIUM" if cnt == 1 else "STANDARD")

        return CustomerContext(
            customer_id=customer_id,
            customer_profile=profile,
            kyc_info=kyc_info,
            historical_risk_rating=risk_rating,
        )

    def _load_transaction_context(
        self,
        customer_id: Optional[str],
        merchant_id: Optional[str],
        triggering_ids: List[str],
        inline: Dict[str, Any],
        sources: List[str],
    ) -> TransactionContext:
        txns: List[Dict[str, Any]] = []
        merchants: List[Dict[str, Any]] = []
        devices: List[Dict[str, Any]] = []
        geos: List[str] = []

        if customer_id:
            txns = self._run_safe(
                f"SELECT t.txn_id, t.customer_id, t.merchant_id, m.merchant_name, m.category, m.merchant_type, "
                f"t.amount, t.channel, t.txn_city, CAST(t.txn_timestamp AS STRING) AS txn_timestamp, t.status "
                f"FROM `card_silver.card_transactions` t "
                f"LEFT JOIN `card_silver.merchants` m ON t.merchant_id = m.merchant_id "
                f"WHERE t.customer_id = '{customer_id}' ORDER BY t.txn_timestamp DESC LIMIT 25"
            )
            if txns:
                sources.append("card_silver.card_transactions")

            events = self._run_safe(
                f"SELECT event_id, event_type, CAST(event_time AS STRING) AS event_time "
                f"FROM `card_silver.account_events` WHERE customer_id = '{customer_id}' "
                f"ORDER BY event_time DESC LIMIT 15"
            )
            if events:
                devices = events
                sources.append("card_silver.account_events")
        elif merchant_id:
            merch_rows = self._run_safe(
                f"SELECT merchant_id, merchant_name, category, merchant_type, city "
                f"FROM `card_silver.merchants` WHERE merchant_id = '{merchant_id}' LIMIT 1"
            )
            if merch_rows:
                merchants = merch_rows
                sources.append("card_silver.merchants")

        if isinstance(inline.get("transactions"), list) and not txns:
            txns = inline["transactions"]

        txns = self.guardrails.mask_rows(txns)

        seen_merch: Dict[str, Dict[str, Any]] = {}
        seen_geos = set()
        for t in txns:
            mid = t.get("merchant_id")
            if mid and mid not in seen_merch:
                seen_merch[mid] = {
                    "merchant_id": mid,
                    "merchant_name": t.get("merchant_name"),
                    "category": t.get("category"),
                    "merchant_type": t.get("merchant_type"),
                }
            city = t.get("txn_city")
            if city:
                seen_geos.add(str(city))

        if seen_merch and not merchants:
            merchants = list(seen_merch.values())
        geos = sorted(seen_geos)

        return TransactionContext(
            related_transactions=txns,
            merchant_info=merchants,
            devices=devices,
            geolocation=geos,
        )

    def _load_investigation_context(
        self,
        alert_id: Optional[str],
        customer_id: Optional[str],
        inline: Dict[str, Any],
        sources: List[str],
    ) -> InvestigationContext:
        notes: List[Dict[str, Any]] = []
        prior_alerts: List[Dict[str, Any]] = []
        resolved: List[Dict[str, Any]] = []
        escalations: List[Dict[str, Any]] = []
        latest_agent = inline.get("latest_run")

        if customer_id:
            notes = self._run_safe(
                f"SELECT note_id, CAST(note_date AS STRING) AS note_date, note_type, note_text "
                f"FROM `card_silver.notes` WHERE customer_id = '{customer_id}' ORDER BY note_date DESC LIMIT 15"
            )
            if notes:
                notes = self.guardrails.mask_rows(notes)
                sources.append("card_silver.notes")

            prior_alerts = self._run_safe(
                f"SELECT alert_id, rule_id, CAST(alert_date AS STRING) AS alert_date, status "
                f"FROM `card_gold.alerts` WHERE customer_id = '{customer_id}' ORDER BY alert_date DESC LIMIT 15"
            )
            for a in prior_alerts:
                st = str(a.get("status") or "").upper()
                if st.startswith("REVIEWED_"):
                    resolved.append(a)
                if "ESCALATE" in st:
                    escalations.append(a)

        if alert_id and not latest_agent:
            run_rows = self._run_safe(
                f"SELECT alert_id, recommendation, confidence, TO_JSON_STRING(output_json) AS output_json_str "
                f"FROM `card_gold.agent_runs` WHERE alert_id = '{alert_id}' "
                f"ORDER BY run_time DESC LIMIT 1"
            )
            if run_rows:
                row = dict(run_rows[0])
                if isinstance(row.get("output_json_str"), str):
                    try:
                        row["dossier"] = json.loads(row["output_json_str"])
                    except Exception:
                        pass
                latest_agent = row
                sources.append("card_gold.agent_runs")

        return InvestigationContext(
            previous_analyst_notes=notes,
            previous_alerts=prior_alerts,
            resolved_fraud_cases=resolved,
            escalations=escalations,
            latest_agent_output=latest_agent,
        )

    def _derive_risk_signals(self, shared: SharedInvestigationContext) -> List[str]:
        signals: List[str] = []
        if shared.alert.rule_id:
            signals.append(f"Rule triggered: {shared.alert.rule_id} ({shared.alert.rule_name or 'N/A'})")
        if (
            shared.alert.observed_value is not None
            and shared.alert.threshold_value is not None
            and shared.alert.observed_value >= shared.alert.threshold_value
        ):
            signals.append(
                f"Threshold breached: observed {shared.alert.observed_value} >= {shared.alert.threshold_value}"
            )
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
        if shared.investigation.latest_agent_output:
            dossier = shared.investigation.latest_agent_output.get("dossier") or {}
            for rf in dossier.get("red_flags", [])[:3]:
                signals.append(f"Agent red flag: {rf}")
        return list(dict.fromkeys(signals))
