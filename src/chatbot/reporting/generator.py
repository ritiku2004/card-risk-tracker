"""
src/chatbot/reporting/generator.py
Reporting capabilities supporting Weekly Fraud Reports, Executive Reports,
Customer Fraud Reports, and SAR Notes generation.
"""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from src.chatbot.analytics import ReadOnlyQueryExecutor
from src.chatbot.context import SharedInvestigationContext
from src.chatbot.guardrails import UserPrincipal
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
    """Generates analyst, executive, weekly, customer, and SAR reports using read-only BigQuery queries."""

    def __init__(self, query_executor: ReadOnlyQueryExecutor):
        self.query_executor = query_executor

    def _safe_query(
        self,
        sql: str,
        label: str,
        principal: Optional[UserPrincipal],
        queries_out: List[str],
    ) -> List[Dict[str, Any]]:
        queries_out.append(sql)
        try:
            rows, _, _ = self.query_executor.execute_readonly_query(
                sql=sql,
                user_question=f"Report query: {label}",
                request_limit=50,
                principal=principal,
                mask_pii=True,
            )
            return rows
        except Exception:
            return []

    def generate(
        self,
        report_type: Literal["weekly", "executive", "customer", "sar"],
        context: Optional[SharedInvestigationContext] = None,
        customer_id: Optional[str] = None,
        principal: Optional[UserPrincipal] = None,
    ) -> CopilotReport:
        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        ctx = context or SharedInvestigationContext()
        cid = customer_id or ctx.customer.customer_id
        queries_out: List[str] = []

        if report_type == "sar":
            return self._generate_sar(ctx, cid, now_ist, principal, queries_out)
        if report_type == "customer":
            return self._generate_customer_report(ctx, cid, now_ist, principal, queries_out)
        if report_type == "executive":
            return self._generate_executive_report(now_ist, principal, queries_out)
        return self._generate_weekly_report(now_ist, principal, queries_out)

    def _generate_weekly_report(
        self, now_ist: str, principal: Optional[UserPrincipal], queries_out: List[str]
    ) -> CopilotReport:
        alert_vol = self._safe_query(
            "SELECT rule_id, status, COUNT(*) AS alert_count, AVG(observed_value) AS avg_observed "
            "FROM `card_gold.alerts` GROUP BY rule_id, status ORDER BY alert_count DESC LIMIT 50",
            "Weekly Alert Volumes & Rule Effectiveness",
            principal,
            queries_out,
        )
        dispute_losses = self._safe_query(
            "SELECT d.status, COUNT(*) AS dispute_count, COALESCE(SUM(t.amount), 0) AS total_amount "
            "FROM `card_silver.disputes` d LEFT JOIN `card_silver.card_transactions` t ON d.txn_id = t.txn_id "
            "GROUP BY d.status LIMIT 20",
            "Weekly Fraud Loss & Disputes",
            principal,
            queries_out,
        )
        productivity = self._safe_query(
            "SELECT recommendation, COUNT(*) AS runs_completed "
            "FROM `card_gold.agent_runs` GROUP BY recommendation LIMIT 10",
            "Analyst & Agent Productivity",
            principal,
            queries_out,
        )

        total_alerts = sum(int(r.get("alert_count", 0)) for r in alert_vol) if alert_vol else 0
        summary = (
            f"Weekly Fraud Report generated at {now_ist}. "
            f"Observed {total_alerts} alert record(s) across {len(alert_vol)} rule/status buckets."
        )
        sections = [
            {"heading": "Alert Volumes & Rule Effectiveness", "rows": alert_vol},
            {"heading": "Fraud Losses & Dispute Breakdown", "rows": dispute_losses},
            {"heading": "Investigation & Analyst Productivity", "rows": productivity},
        ]
        recs = [
            "Prioritize ESCALATE-tagged alerts with repeat rule triggers.",
            "Review rules with high REVIEWED_CLEAR rates for threshold tuning.",
        ]
        md = self._format_markdown("Weekly Fraud Operations Report", now_ist, summary, sections, recs)
        return CopilotReport(
            report_type="weekly",
            title="Weekly Fraud Operations Report",
            generated_at_ist=now_ist,
            executive_summary=summary,
            sections=sections,
            recommendations=recs,
            markdown=md,
            queries_executed=queries_out,
        )

    def _generate_executive_report(
        self, now_ist: str, principal: Optional[UserPrincipal], queries_out: List[str]
    ) -> CopilotReport:
        hotspots = self._safe_query(
            "SELECT merchant_id, merchant_name, category, city, cards_used, cards_later_defrauded "
            "FROM `card_gold.merchant_fraud_links` ORDER BY cards_later_defrauded DESC LIMIT 10",
            "Executive Risk Hotspots",
            principal,
            queries_out,
        )
        trends = self._safe_query(
            "SELECT rule_id, COUNT(*) AS total_alerts "
            "FROM `card_gold.alerts` GROUP BY rule_id ORDER BY total_alerts DESC LIMIT 10",
            "Executive Alert Trends",
            principal,
            queries_out,
        )
        summary = (
            f"Executive Fraud Risk Briefing ({now_ist}): "
            f"Analyzed {len(trends)} active rule categories and {len(hotspots)} merchant compromise hotspots."
        )
        sections = [
            {"heading": "Fraud Rule Trends", "rows": trends},
            {"heading": "Merchant & Geographic Risk Hotspots", "rows": hotspots},
        ]
        recs = [
            "Deploy enhanced controls on merchants with elevated cards_later_defrauded counts.",
            "Expand automated velocity and ATO monitoring across high-risk online categories.",
        ]
        md = self._format_markdown("Executive Fraud Risk Report", now_ist, summary, sections, recs)
        return CopilotReport(
            report_type="executive",
            title="Executive Fraud Risk Report",
            generated_at_ist=now_ist,
            executive_summary=summary,
            sections=sections,
            recommendations=recs,
            markdown=md,
            queries_executed=queries_out,
        )

    def _generate_customer_report(
        self,
        ctx: SharedInvestigationContext,
        customer_id: Optional[str],
        now_ist: str,
        principal: Optional[UserPrincipal],
        queries_out: List[str],
    ) -> CopilotReport:
        cid = customer_id or "UNKNOWN"
        alerts = self._safe_query(
            f"SELECT alert_id, rule_id, CAST(alert_date AS STRING) AS alert_date, observed_value, threshold_value, status "
            f"FROM `card_gold.alerts` WHERE customer_id = '{cid}' ORDER BY alert_date DESC LIMIT 25",
            "Customer Alert History",
            principal,
            queries_out,
        )
        disputes = self._safe_query(
            f"SELECT dispute_id, txn_id, CAST(dispute_date AS STRING) AS dispute_date, reason, status "
            f"FROM `card_silver.disputes` WHERE customer_id = '{cid}' ORDER BY dispute_date DESC LIMIT 25",
            "Customer Fraud & Dispute History",
            principal,
            queries_out,
        )
        investigations = self._safe_query(
            f"SELECT r.alert_id, r.recommendation, r.confidence, CAST(r.run_time AS STRING) AS run_time "
            f"FROM `card_gold.agent_runs` r JOIN `card_gold.alerts` a ON r.alert_id = a.alert_id "
            f"WHERE a.customer_id = '{cid}' ORDER BY r.run_time DESC LIMIT 15",
            "Customer Investigation Summaries",
            principal,
            queries_out,
        )
        summary = (
            f"Customer Fraud & Risk Report for {cid}: "
            f"{len(alerts)} alert(s), {len(disputes)} dispute(s), and {len(investigations)} investigation run(s) found."
        )
        sections = [
            {"heading": "Alert History", "rows": alerts},
            {"heading": "Dispute & Fraud History", "rows": disputes},
            {"heading": "Investigation Summaries", "rows": investigations},
        ]
        recs = [
            "Verify recent contact/device modifications before clearing open alerts.",
        ]
        md = self._format_markdown(f"Customer Fraud Report — {cid}", now_ist, summary, sections, recs)
        return CopilotReport(
            report_type="customer",
            title=f"Customer Fraud Report — {cid}",
            generated_at_ist=now_ist,
            executive_summary=summary,
            sections=sections,
            recommendations=recs,
            markdown=md,
            queries_executed=queries_out,
        )

    def _generate_sar(
        self,
        ctx: SharedInvestigationContext,
        customer_id: Optional[str],
        now_ist: str,
        principal: Optional[UserPrincipal],
        queries_out: List[str],
    ) -> CopilotReport:
        cid = customer_id or ctx.customer.customer_id or "N/A"
        aid = ctx.alert.alert_id or "N/A"
        rule_id = ctx.alert.rule_id or "N/A"
        signals = ctx.existing_risk_signals or ["Triggered rule review required"]
        summary = (
            f"SAR Narrative Draft for Alert {aid} (Customer: {cid}, Rule: {rule_id}). "
            f"Observed value {ctx.alert.observed_value} vs threshold {ctx.alert.threshold_value}. "
            f"Key risk signals: {'; '.join(signals[:4])}."
        )
        sections = [
            {
                "heading": "Subject & Alert Identification",
                "rows": [{"alert_id": aid, "customer_id": cid, "rule_id": rule_id, "status": ctx.alert.current_status}],
            },
            {
                "heading": "Suspicious Activity Signals",
                "rows": [{"signal": s} for s in signals],
            },
        ]
        recs = [
            "Review supporting transaction and repayment evidence prior to regulatory filing.",
            "Confirm PII masking compliance before exporting SAR notes externally.",
        ]
        md = self._format_markdown(f"SAR Notes — {aid}", now_ist, summary, sections, recs)
        return CopilotReport(
            report_type="sar",
            title=f"SAR Notes — {aid}",
            generated_at_ist=now_ist,
            executive_summary=summary,
            sections=sections,
            recommendations=recs,
            markdown=md,
            queries_executed=queries_out,
        )

    @staticmethod
    def _format_markdown(
        title: str,
        now_ist: str,
        summary: str,
        sections: List[Dict[str, Any]],
        recommendations: List[str],
    ) -> str:
        lines = [f"# {title}", f"*Generated: {now_ist}*", "", "## Executive Summary", summary, ""]
        for sec in sections:
            lines.append(f"## {sec['heading']}")
            rows = sec.get("rows") or []
            if not rows:
                lines.append("_No records found for this section._")
            else:
                for row in rows[:10]:
                    lines.append("- " + ", ".join(f"{k}: {v}" for k, v in row.items()))
            lines.append("")
        lines.append("## Recommendations")
        for r in recommendations:
            lines.append(f"- {r}")
        return "\n".join(lines)
