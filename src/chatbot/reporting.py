"""
src/chatbot/reporting.py
Generates Weekly Fraud Reports, Executive Reports, Customer Reports, and SAR Notes.
"""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.sql_engine import ReadOnlyQueryExecutor
from src.warehouse.bq_client import IST


class CopilotReport(BaseModel):
    report_type: Literal["weekly", "executive", "customer", "sar"]
    title: str
    generated_at_ist: str
    executive_summary: str
    sections: List[Dict[str, Any]] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)
    markdown: str = ""
    queries_executed: List[str] = Field(default_factory=list)


class ReportGenerator:
    def __init__(self, query_executor: ReadOnlyQueryExecutor):
        self.query_executor = query_executor

    def _safe_query(self, sql: str, label: str, queries_out: List[str]) -> List[Dict[str, Any]]:
        queries_out.append(sql)
        try:
            rows, _, _ = self.query_executor.execute_readonly_query(
                sql=sql, user_question=f"Report: {label}", request_limit=50, mask_pii=True
            )
            return rows
        except Exception:
            return []

    def generate(
        self,
        report_type: Literal["weekly", "executive", "customer", "sar"],
        context: Optional[SharedInvestigationContext] = None,
        customer_id: Optional[str] = None,
    ) -> CopilotReport:
        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        ctx = context or SharedInvestigationContext()
        cid = customer_id or ctx.customer.customer_id
        queries_out: List[str] = []

        if report_type == "sar":
            aid = ctx.alert.alert_id or "N/A"
            signals = ctx.existing_risk_signals or ["Triggered rule review required"]
            summary = f"SAR Narrative for Alert {aid} (Customer: {cid or 'N/A'}, Rule: {ctx.alert.rule_id or 'N/A'}). Signals: {'; '.join(signals[:4])}."
            sections = [
                {"heading": "Alert Identification", "rows": [{"alert_id": aid, "customer_id": cid or "N/A", "rule_id": ctx.alert.rule_id or "N/A"}]},
                {"heading": "Suspicious Activity Signals", "rows": [{"signal": s} for s in signals]},
            ]
            recs = ["Review supporting transactions and notes prior to regulatory filing."]
            return self._build("sar", f"SAR Notes — {aid}", now_ist, summary, sections, recs, queries_out)

        if report_type == "customer":
            target = cid or "UNKNOWN"
            alerts = self._safe_query(f"SELECT alert_id, rule_id, CAST(alert_date AS STRING) AS alert_date, status FROM `card_gold.alerts` WHERE customer_id = '{target}' ORDER BY alert_date DESC LIMIT 25", "Customer Alerts", queries_out)
            disputes = self._safe_query(f"SELECT dispute_id, txn_id, CAST(dispute_date AS STRING) AS dispute_date, reason, status FROM `card_silver.disputes` WHERE customer_id = '{target}' ORDER BY dispute_date DESC LIMIT 25", "Customer Disputes", queries_out)
            summary = f"Customer Fraud Report for {target}: {len(alerts)} alert(s) and {len(disputes)} dispute(s) found."
            sections = [{"heading": "Alert History", "rows": alerts}, {"heading": "Dispute History", "rows": disputes}]
            return self._build("customer", f"Customer Fraud Report — {target}", now_ist, summary, sections, ["Verify recent security events before clearing open alerts."], queries_out)

        if report_type == "executive":
            hotspots = self._safe_query("SELECT merchant_id, merchant_name, category, city, cards_used, cards_later_defrauded FROM `card_gold.merchant_fraud_links` ORDER BY cards_later_defrauded DESC LIMIT 10", "Merchant Hotspots", queries_out)
            trends = self._safe_query("SELECT rule_id, COUNT(*) AS total_alerts FROM `card_gold.alerts` GROUP BY rule_id ORDER BY total_alerts DESC LIMIT 10", "Rule Trends", queries_out)
            summary = f"Executive Fraud Briefing ({now_ist}): Analyzed {len(trends)} rule categories and {len(hotspots)} merchant hotspots."
            sections = [{"heading": "Fraud Rule Trends", "rows": trends}, {"heading": "Merchant Risk Hotspots", "rows": hotspots}]
            return self._build("executive", "Executive Fraud Risk Report", now_ist, summary, sections, ["Prioritize monitoring on merchants with elevated cards_later_defrauded counts."], queries_out)

        # Weekly default
        alert_vol = self._safe_query("SELECT rule_id, status, COUNT(*) AS alert_count FROM `card_gold.alerts` GROUP BY rule_id, status ORDER BY alert_count DESC LIMIT 50", "Alert Volumes", queries_out)
        disputes = self._safe_query("SELECT d.status, COUNT(*) AS dispute_count, COALESCE(SUM(t.amount), 0) AS total_amount FROM `card_silver.disputes` d LEFT JOIN `card_silver.card_transactions` t ON d.txn_id = t.txn_id GROUP BY d.status LIMIT 20", "Dispute Losses", queries_out)
        runs = self._safe_query("SELECT recommendation, COUNT(*) AS runs_completed FROM `card_gold.agent_runs` GROUP BY recommendation LIMIT 10", "Productivity", queries_out)
        total_alerts = sum(int(r.get("alert_count", 0)) for r in alert_vol) if alert_vol else 0
        summary = f"Weekly Fraud Report ({now_ist}): {total_alerts} alert(s) across {len(alert_vol)} rule/status buckets."
        sections = [{"heading": "Alert Volumes & Rule Effectiveness", "rows": alert_vol}, {"heading": "Disputes & Losses", "rows": disputes}, {"heading": "Investigation Productivity", "rows": runs}]
        return self._build("weekly", "Weekly Fraud Operations Report", now_ist, summary, sections, ["Prioritize ESCALATE-tagged alerts.", "Tune rules with high false-positive rates."], queries_out)

    @staticmethod
    def _build(
        report_type: Literal["weekly", "executive", "customer", "sar"],
        title: str, now_ist: str, summary: str,
        sections: List[Dict[str, Any]], recs: List[str], queries: List[str],
    ) -> CopilotReport:
        lines = [f"# {title}", f"*Generated: {now_ist}*", "", "## Executive Summary", summary, ""]
        for sec in sections:
            lines.append(f"## {sec['heading']}")
            for row in (sec.get("rows") or [])[:10]:
                lines.append("- " + ", ".join(f"{k}: {v}" for k, v in row.items()))
            if not sec.get("rows"):
                lines.append("_No records found._")
            lines.append("")
        lines.append("## Recommendations")
        lines.extend(f"- {r}" for r in recs)
        return CopilotReport(
            report_type=report_type, title=title, generated_at_ist=now_ist,
            executive_summary=summary, sections=sections, recommendations=recs,
            markdown="\n".join(lines), queries_executed=queries,
        )
