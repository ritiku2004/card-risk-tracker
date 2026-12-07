"""
src/chatbot/reporting.py
Generates Weekly Fraud Reports, Executive Reports, Customer Reports, and SAR Notes.
"""

from datetime import datetime
import json
from typing import Any, Dict, List, Literal, Optional

from google.genai import types as genai_types
from pydantic import BaseModel, Field

from src.chatbot.context import SharedInvestigationContext
from src.chatbot.sql_engine import DynamicSQLGenerator, ReadOnlyQueryExecutor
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
    def __init__(
        self,
        query_executor: ReadOnlyQueryExecutor,
        sql_generator: Optional[DynamicSQLGenerator] = None,
    ):
        self.query_executor = query_executor
        self.sql_generator = sql_generator

    def _safe_query(self, sql: str, label: str, queries_out: List[str]) -> List[Dict[str, Any]]:
        queries_out.append(sql)
        try:
            rows, _, _ = self.query_executor.execute_readonly_query(
                sql=sql, user_question=f"Report: {label}", request_limit=50, mask_pii=True
            )
            return rows
        except Exception:
            return []

    def _dynamic_query(
        self,
        question: str,
        context: SharedInvestigationContext,
        label: str,
        queries_out: List[str],
        conversation_history: str = "",
    ) -> List[Dict[str, Any]]:
        if not self.sql_generator:
            return []
        try:
            sql, _ = self.sql_generator.generate(
                question=question,
                context=context,
                conversation_history=conversation_history,
            )
            return self._safe_query(sql, label, queries_out)
        except Exception:
            return []

    def generate(
        self,
        report_type: Literal["weekly", "executive", "customer", "sar"] = "weekly",
        context: Optional[SharedInvestigationContext] = None,
        user_question: Optional[str] = None,
        conversation_history: str = "",
    ) -> CopilotReport:
        now_ist = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        ctx = context or SharedInvestigationContext()
        queries_out: List[str] = []
        request = (user_question or f"Generate a {report_type} fraud report.").strip()

        if not self.sql_generator:
            return self._build(report_type, "Fraud Report", now_ist,
                "Report data could not be generated because the language model is unavailable.",
                [], [], queries_out)

        rows = self._dynamic_query(
            request, ctx, "Report", queries_out, conversation_history=conversation_history
        )
        system_instruction = """You are a fraud-risk report analyst.
Use only the user's report request, active investigation context, and supplied warehouse rows.
Do not invent metrics, records, totals, or dates.
Return valid JSON with title, executive_summary, sections, and recommendations.
Sections must be objects containing heading and rows. Rows must be key/value objects.
Choose the structure according to the request; do not use a fixed report template."""

        payload = {
            "title": "Fraud Report",
            "executive_summary": "No warehouse rows were returned for this report request.",
            "sections": [],
            "recommendations": [],
        }
        client = getattr(self.sql_generator, "genai_client", None)
        model_name = getattr(self.sql_generator, "model_name", "gemini-3.5-flash")
        if client:
            try:
                resp = client.models.generate_content(
                    model=model_name,
                    contents=json.dumps({"user_request": request, "active_context": ctx.to_prompt_summary(), "rows": rows}, default=str),
                    config=genai_types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        temperature=0.0,
                    ),
                )
                parsed = json.loads(resp.text or "{}")
                if isinstance(parsed, dict):
                    payload = {
                        "title": str(parsed.get("title") or "Fraud Report"),
                        "executive_summary": str(parsed.get("executive_summary") or payload["executive_summary"]),
                        "sections": parsed.get("sections") if isinstance(parsed.get("sections"), list) else [],
                        "recommendations": parsed.get("recommendations") if isinstance(parsed.get("recommendations"), list) else [],
                    }
            except Exception:
                payload["sections"] = [{"heading": "Report Data", "rows": rows}] if rows else []

        if rows and not payload["sections"]:
            payload["sections"] = [{"heading": "Report Data", "rows": rows}]

        return self._build(report_type, payload["title"], now_ist,
            payload["executive_summary"], payload["sections"],
            payload["recommendations"], queries_out)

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
