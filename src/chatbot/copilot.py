"""
src/chatbot/copilot.py
Main Fraud Investigation Copilot orchestrator.
Clean, readable entry point wiring Guardrails, Context, Memory, Planning,
Dynamic SQL, Autonomous Investigation, Reporting, Audit Trail, and Observability.
"""

import logging
import os
import time
from typing import Any, Dict, List, Literal, Optional
from google.genai import Client as GenAIClient
from pydantic import BaseModel, Field

from src.chatbot.context import ContextEngine, SharedInvestigationContext, UIContextInput
from src.chatbot.guardrails import PIIMasker, PromptInjectionGuard
from src.chatbot.investigation import (
    AutonomousInvestigationEngine,
    ExecutionPlanner,
    InvestigationConfidence,
    InvestigationFindings,
)
from src.chatbot.knowledge import (
    FraudKnowledgeBase,
    RuleIntelligenceRepository,
    SchemaKnowledgeRepository,
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
    get_schema_repository,
)
from src.chatbot.reporting import CopilotReport, ReportGenerator
from src.chatbot.sql_engine import DynamicSQLGenerator, ReadOnlyQueryExecutor
from src.chatbot.tracking import (
    AuditedQuery,
    AuditTrailStore,
    ConversationMemoryStore,
    CopilotTraceMetric,
    CostMetrics,
    InvestigationAuditRecord,
    InvestigationTelemetry,
    LatencyMetrics,
    ObservabilityTracker,
)
from src.core.warehouse import resolve_project_id

logger = logging.getLogger("card_risk.chatbot.copilot")


def resolve_region() -> str:
    for env_key in ("GOOGLE_CLOUD_REGION", "VERTEXAI_LOCATION", "GCP_REGION", "CLOUD_ML_REGION"):
        val = os.environ.get(env_key)
        if val and val.strip():
            return val.strip()
    return "asia-south1"


class CopilotChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CopilotClarificationOption(BaseModel):
    label: str
    value: str
    description: Optional[str] = None


class CopilotRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: Optional[str] = Field(default="default", max_length=128)
    conversation_history: List[CopilotChatMessage] = Field(default_factory=list, max_length=10)
    ui_context: Optional[UIContextInput] = None
    include_sql: bool = True
    max_rows: Optional[int] = Field(default=100, ge=1, le=500)


class CopilotResponse(BaseModel):
    status: Literal["SUCCESS", "CLARIFICATION_NEEDED", "DIRECT_RESPONSE", "BLOCKED", "ERROR"]
    intent: str
    mode: Literal["standalone", "context_aware"] = "standalone"
    page_type: str = "standalone"
    user_question: str
    business_summary: str
    result_highlights: List[str] = Field(default_factory=list)
    detailed_data: List[Dict[str, Any]] = Field(default_factory=list)
    data_columns: List[str] = Field(default_factory=list)
    generated_sql: Optional[str] = None
    clarification_question: Optional[str] = None
    clarification_options: List[CopilotClarificationOption] = Field(default_factory=list)
    investigation_findings: Optional[InvestigationFindings] = None
    confidence: Optional[InvestigationConfidence] = None
    report: Optional[CopilotReport] = None
    context_snapshot: Optional[SharedInvestigationContext] = None
    audit_id: Optional[str] = None
    trace_id: Optional[str] = None
    execution_time_ms: float = 0.0
    rows_count: int = 0
    tables_accessed: List[str] = Field(default_factory=list)
    bytes_processed: Optional[int] = None
    error_message: Optional[str] = None


class FraudCopilotService:
    """Next-generation Fraud Investigation Copilot (Standalone + Context-Aware)."""

    def __init__(
        self,
        query_executor: Optional[ReadOnlyQueryExecutor] = None,
        schema_repo: Optional[SchemaKnowledgeRepository] = None,
        fraud_kb: Optional[FraudKnowledgeBase] = None,
        rule_repo: Optional[RuleIntelligenceRepository] = None,
        model_name: str = "gemini-2.5-flash",
    ):
        self.query_executor = query_executor or ReadOnlyQueryExecutor()
        self.schema_repo = schema_repo or get_schema_repository()
        self.fraud_kb = fraud_kb or get_fraud_knowledge_base()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()
        self.audit_store = AuditTrailStore()
        self.observability = ObservabilityTracker()
        self.memory = ConversationMemoryStore()

        self.region = resolve_region()
        chosen = os.environ.get("GEMINI_MODEL") or model_name
        self.model_name = "gemini-2.5-flash" if "3.5" in chosen else chosen
        self.genai_client = self._init_genai_client()

        self.context_engine = ContextEngine(query_runner=self._context_query_runner)
        self.planner = ExecutionPlanner(
            fraud_kb=self.fraud_kb,
            rule_repo=self.rule_repo,
            genai_client=self.genai_client,
            model_name=self.model_name,
        )
        self.sql_generator = DynamicSQLGenerator(
            schema_repo=self.schema_repo, genai_client=self.genai_client, model_name=self.model_name
        )
        self.investigation_engine = AutonomousInvestigationEngine(
            sql_generator=self.sql_generator,
            query_executor=self.query_executor,
            genai_client=self.genai_client,
            model_name=self.model_name,
        )
        self.report_generator = ReportGenerator(query_executor=self.query_executor)

    def _init_genai_client(self) -> Optional[GenAIClient]:
        api_key = os.environ.get("GEMINI_API_KEY")
        use_vertex_env = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI")
        bq_client_live = getattr(self.query_executor.warehouse_client, "client", None) is not None
        use_vertex = (
            use_vertex_env.lower() == "true"
            if use_vertex_env is not None
            else bq_client_live
        )
        bq_proj = getattr(self.query_executor.warehouse_client, "project_id", None)
        project = resolve_project_id(bq_proj)
        try:
            if api_key:
                return GenAIClient(api_key=api_key)
            if use_vertex and project:
                return GenAIClient(vertexai=True, project=project, location=self.region)
        except Exception as e:
            logger.info(f"Copilot GenAI Client running in deterministic fallback mode: {e}")
        return None

    def _context_query_runner(self, sql: str) -> List[Dict[str, Any]]:
        rows, _, _ = self.query_executor.execute_readonly_query(
            sql=sql, user_question="context_enrichment", request_limit=50, mask_pii=True
        )
        return rows

    def process_request(self, request: CopilotRequest) -> CopilotResponse:
        t_start = time.perf_counter()
        session_id = request.session_id or "default"
        question = request.question.strip()

        # 1. Prompt Injection Check
        sec = PromptInjectionGuard.inspect(question)
        if not sec.is_safe:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id,
                    user_question=question,
                    reasoning_steps=[f"Blocked by PromptInjectionGuard: {sec.category}"],
                    final_response=sec.reason or "Blocked by prompt security guardrails.",
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(operation="blocked", status="BLOCKED", latency=LatencyMetrics(total_time_ms=total_ms))
            )
            return CopilotResponse(
                status="BLOCKED",
                intent="SECURITY_BLOCKED",
                user_question=question,
                business_summary="Request blocked by Copilot security guardrails.",
                error_message=sec.reason,
                audit_id=audit.audit_id,
                trace_id=trace.trace_id,
                execution_time_ms=total_ms,
            )

        # 2. Context Resolution & Session Memory
        t_ctx = time.perf_counter()
        sess = self.memory.get_session(session_id)
        ui_ctx = request.ui_context or UIContextInput(
            page_type=sess.active_page_type if sess.active_page_type in (
                "standalone", "alert_details", "investigation", "customer_profile", "transaction_timeline", "case_management"
            ) else "standalone",
            alert_id=sess.active_alert_id,
            customer_id=sess.active_customer_id,
        )
        shared_ctx = self.context_engine.build_context(ui_context=ui_ctx, question=question)
        if request.ui_context and request.ui_context.page_type == "standalone" and not request.ui_context.alert_id and not shared_ctx.alert.alert_id:
            sess.active_alert_id = None
            sess.active_customer_id = shared_ctx.customer.customer_id
            sess.active_page_type = "standalone"
        else:
            self.memory.update_entities(
                session_id, alert_id=shared_ctx.alert.alert_id, customer_id=shared_ctx.customer.customer_id, page_type=shared_ctx.page_type
            )
        retrieval_ms = round((time.perf_counter() - t_ctx) * 1000, 2)

        history_str = "\n".join(
            f"{m.role.title()}: {m.content}" for m in request.conversation_history[-10:]
        ) or self.memory.format_history(session_id)

        # 3. Planning
        t_plan = time.perf_counter()
        plan = self.planner.plan(question, shared_ctx)
        planning_ms = round((time.perf_counter() - t_plan) * 1000, 2)
        self.memory.append_turn(session_id, "user", question, intent=plan.intent)

        if plan.intent == "CLARIFICATION" or plan.is_ambiguous:
            msg = plan.clarification_question or "Please clarify the target entity."
            self.memory.append_turn(session_id, "assistant", msg, intent="CLARIFICATION")
            return CopilotResponse(
                status="CLARIFICATION_NEEDED",
                intent="CLARIFICATION",
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary=msg,
                clarification_question=msg,
                clarification_options=[CopilotClarificationOption(**o) for o in plan.clarification_options],
                context_snapshot=shared_ctx,
                execution_time_ms=round((time.perf_counter() - t_start) * 1000, 2),
            )

        if plan.intent in ("DIRECT_ANSWER", "KNOWLEDGE_EXPLANATION") and plan.direct_response:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            resp_text = PIIMasker.mask_text(plan.direct_response)
            self.memory.append_turn(session_id, "assistant", resp_text, intent=plan.intent)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id, customer_id=shared_ctx.customer.customer_id,
                    user_question=question, generated_plan=plan.steps or [plan.reasoning],
                    reasoning_steps=[plan.reasoning], final_response=resp_text,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation=plan.intent.lower(), mode=shared_ctx.mode,
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, total_time_ms=total_ms),
                )
            )
            return CopilotResponse(
                status="DIRECT_RESPONSE", intent=plan.intent, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=resp_text,
                result_highlights=["Knowledge & Policy Intelligence", "No database scan required"],
                context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id, execution_time_ms=total_ms,
            )

        if plan.intent == "AUTONOMOUS_INVESTIGATION":
            t_inv = time.perf_counter()
            inv_out = self.investigation_engine.investigate(context=shared_ctx, question=question)
            inv_ms = round((time.perf_counter() - t_inv) * 1000, 2)
            findings: InvestigationFindings = inv_out["findings"]
            token_usage = inv_out["token_usage"]
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)

            tables = sorted({t for q in findings.queries_executed for t in q.tables_accessed})
            query_ms = round(sum(q.execution_time_ms for q in findings.queries_executed), 2)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                    alert_id=findings.alert_id, customer_id=findings.customer_id, user_question=question,
                    generated_plan=plan.steps,
                    generated_queries=[
                        AuditedQuery(sql=q.sql, status=q.status, tables_accessed=q.tables_accessed, rows_returned=q.rows_returned, execution_time_ms=q.execution_time_ms, error=q.error)
                        for q in findings.queries_executed
                    ],
                    data_retrieved=inv_out.get("collected_rows", []),
                    reasoning_steps=findings.reasoning_steps,
                    findings=findings.model_dump(),
                    final_response=findings.executive_summary,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="autonomous_investigation", mode=shared_ctx.mode,
                    cost=CostMetrics(tokens_used=token_usage.get("total_tokens", 0), prompt_tokens=token_usage.get("prompt_tokens", 0), completion_tokens=token_usage.get("completion_tokens", 0)),
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, query_execution_time_ms=query_ms, total_time_ms=total_ms),
                    investigation=InvestigationTelemetry(number_of_queries_generated=len(findings.queries_executed), number_of_tables_accessed=len(tables), tables_accessed=tables, investigation_duration_ms=inv_ms, confidence_score=findings.confidence_level.score),
                )
            )
            self.memory.update_entities(session_id, investigation_id=findings.investigation_id)
            self.memory.append_turn(session_id, "assistant", findings.executive_summary, intent="AUTONOMOUS_INVESTIGATION")
            return CopilotResponse(
                status="SUCCESS", intent="AUTONOMOUS_INVESTIGATION", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=findings.executive_summary,
                result_highlights=[],
                detailed_data=[],
                data_columns=[],
                generated_sql=None,
                investigation_findings=findings, confidence=findings.confidence_level,
                context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id,
                execution_time_ms=total_ms,
                rows_count=sum(q.rows_returned for q in findings.queries_executed),
                tables_accessed=tables,
            )

        if plan.intent == "REPORT_GENERATION":
            rtype = plan.report_type or "weekly"
            report = self.report_generator.generate(report_type=rtype, context=shared_ctx, customer_id=shared_ctx.customer.customer_id)
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id, customer_id=shared_ctx.customer.customer_id,
                    user_question=question, generated_plan=plan.steps,
                    generated_queries=[AuditedQuery(sql=s, status="EXECUTED") for s in report.queries_executed],
                    findings=report.model_dump(), final_response=report.executive_summary,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation=f"report_{rtype}", mode=shared_ctx.mode,
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, total_time_ms=total_ms),
                    investigation=InvestigationTelemetry(number_of_queries_generated=len(report.queries_executed)),
                )
            )
            self.memory.append_turn(session_id, "assistant", report.executive_summary, intent="REPORT_GENERATION")
            return CopilotResponse(
                status="SUCCESS", intent="REPORT_GENERATION", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=report.executive_summary,
                result_highlights=[report.title, f"Sections: {len(report.sections)}", f"Recommendations: {len(report.recommendations)}"],
                report=report, context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id, execution_time_ms=total_ms,
            )

        # Default: Dynamic SQL Data Query
        try:
            generated_sql, sql_tokens = self.sql_generator.generate(question=question, context=shared_ctx, conversation_history=history_str)
            t_q = time.perf_counter()
            try:
                rows, validation, metric = self.query_executor.execute_readonly_query(
                    sql=generated_sql, user_question=question, request_limit=request.max_rows or 100, mask_pii=True
                )
            except PermissionError:
                raise
            except Exception as exec_err:
                healed = self.sql_generator.repair_sql(generated_sql, str(exec_err), question, shared_ctx)
                if healed and healed.strip() != generated_sql.strip():
                    rows, validation, metric = self.query_executor.execute_readonly_query(
                        sql=healed, user_question=question, request_limit=request.max_rows or 100, mask_pii=True
                    )
                else:
                    raise exec_err
            query_ms = round((time.perf_counter() - t_q) * 1000, 2)

            t_syn = time.perf_counter()
            synthesis, syn_tokens = self.investigation_engine.synthesize_query_results(question, validation.sanitized_sql, rows, history_str)
            syn_ms = round((time.perf_counter() - t_syn) * 1000, 2)
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)

            summary_text = PIIMasker.mask_text(synthesis.get("business_summary", "Query completed successfully."))
            highlights = [PIIMasker.mask_text(h) for h in synthesis.get("result_highlights", [])]

            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id, customer_id=shared_ctx.customer.customer_id,
                    user_question=question, generated_plan=plan.steps,
                    generated_queries=[AuditedQuery(sql=validation.sanitized_sql, status="EXECUTED", tables_accessed=validation.tables_accessed, rows_returned=len(rows), execution_time_ms=metric.execution_time_ms)],
                    data_retrieved=rows[:20], reasoning_steps=[plan.reasoning], final_response=summary_text,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="database_query", mode=shared_ctx.mode,
                    cost=CostMetrics(
                        tokens_used=sql_tokens.get("total_tokens", 0) + syn_tokens.get("total_tokens", 0),
                        prompt_tokens=sql_tokens.get("prompt_tokens", 0) + syn_tokens.get("prompt_tokens", 0),
                        completion_tokens=sql_tokens.get("completion_tokens", 0) + syn_tokens.get("completion_tokens", 0),
                    ),
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, query_execution_time_ms=query_ms, response_generation_time_ms=syn_ms, total_time_ms=total_ms),
                    investigation=InvestigationTelemetry(number_of_queries_generated=1, number_of_tables_accessed=len(validation.tables_accessed), tables_accessed=validation.tables_accessed),
                )
            )
            self.memory.append_turn(session_id, "assistant", summary_text, intent="DATABASE_QUERY")
            return CopilotResponse(
                status="SUCCESS", intent="DATABASE_QUERY", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=summary_text, result_highlights=highlights,
                detailed_data=rows, data_columns=list(rows[0].keys()) if rows else [],
                generated_sql=validation.sanitized_sql if request.include_sql else None,
                context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id,
                execution_time_ms=total_ms, rows_count=len(rows), tables_accessed=validation.tables_accessed,
                bytes_processed=metric.bytes_processed,
            )

        except PermissionError as exc:
            return CopilotResponse(
                status="ERROR", intent="DATABASE_QUERY", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary="Query safety check failed.", error_message=str(exc),
                execution_time_ms=round((time.perf_counter() - t_start) * 1000, 2),
            )
        except Exception as exc:
            logger.error(f"Copilot error for '{question}': {exc}")
            return CopilotResponse(
                status="ERROR", intent="DATABASE_QUERY", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary="An error occurred while analyzing the data.", error_message=str(exc),
                execution_time_ms=round((time.perf_counter() - t_start) * 1000, 2),
            )


_copilot_service_instance: Optional[FraudCopilotService] = None


def get_copilot_service() -> FraudCopilotService:
    global _copilot_service_instance
    if _copilot_service_instance is None:
        _copilot_service_instance = FraudCopilotService()
    return _copilot_service_instance
