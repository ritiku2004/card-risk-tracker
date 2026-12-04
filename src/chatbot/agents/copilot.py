"""
src/chatbot/agents/copilot.py
Top-level Fraud Investigation Copilot orchestrator.
Decoupled from underlying fraud agents while consuming Shared Context.
Integrates Guardrails, Context Engine, Memory, Planner, Dynamic SQL, Read-Only Execution,
Autonomous Investigation, Reporting, Audit Trail, and Observability.
"""

import logging
import os
import time
from typing import Any, Dict, List, Literal, Optional
from google.genai import Client as GenAIClient
from pydantic import BaseModel, Field

from src.chatbot.analytics import ReadOnlyQueryExecutor
from src.chatbot.audit import AuditedQuery, AuditTrailStore, InvestigationAuditRecord
from src.chatbot.context import ContextEngine, SharedInvestigationContext, UIContextInput
from src.chatbot.guardrails import GuardrailsManager
from src.chatbot.investigations import AutonomousInvestigationEngine, InvestigationFindings
from src.chatbot.knowledge import (
    FraudKnowledgeBase,
    RuleIntelligenceRepository,
    SchemaKnowledgeRepository,
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
    get_schema_repository,
)
from src.chatbot.memory import ConversationMemoryStore
from src.chatbot.observability import (
    CopilotTraceMetric,
    CostMetrics,
    InvestigationTelemetry,
    LatencyMetrics,
    ObservabilityTracker,
)
from src.chatbot.planner import ExecutionPlanner
from src.chatbot.query_generation import DynamicSQLGenerator
from src.chatbot.reasoning import InvestigationConfidence, InvestigationReasoner
from src.chatbot.reporting import CopilotReport, ReportGenerator
from src.core.warehouse import resolve_project_id

logger = logging.getLogger("card_risk.chatbot.agents.copilot")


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
    user_id: Optional[str] = Field(default="analyst_user", max_length=128)
    user_role: Optional[str] = Field(default="analyst", max_length=64)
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
    """Next-generation Fraud Investigation Copilot service."""

    def __init__(
        self,
        query_executor: Optional[ReadOnlyQueryExecutor] = None,
        schema_repo: Optional[SchemaKnowledgeRepository] = None,
        fraud_kb: Optional[FraudKnowledgeBase] = None,
        rule_repo: Optional[RuleIntelligenceRepository] = None,
        audit_store: Optional[AuditTrailStore] = None,
        observability: Optional[ObservabilityTracker] = None,
        memory_store: Optional[ConversationMemoryStore] = None,
        model_name: str = "gemini-2.5-flash",
    ):
        self.guardrails = GuardrailsManager()
        self.query_executor = query_executor or ReadOnlyQueryExecutor(guardrails=self.guardrails)
        self.schema_repo = schema_repo or get_schema_repository()
        self.fraud_kb = fraud_kb or get_fraud_knowledge_base()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()
        self.audit_store = audit_store or AuditTrailStore()
        self.observability = observability or ObservabilityTracker()
        self.memory = memory_store or ConversationMemoryStore()

        self.region = resolve_region()
        chosen_model = os.environ.get("GEMINI_MODEL") or model_name
        if "3.5" in chosen_model:
            chosen_model = "gemini-2.5-flash"
        self.model_name = chosen_model
        self.genai_client = self._init_genai_client()

        self.context_engine = ContextEngine(
            query_runner=self._context_query_runner,
            guardrails=self.guardrails,
        )
        self.planner = ExecutionPlanner(
            fraud_kb=self.fraud_kb,
            rule_repo=self.rule_repo,
            genai_client=self.genai_client,
            model_name=self.model_name,
        )
        self.sql_generator = DynamicSQLGenerator(
            schema_repo=self.schema_repo,
            genai_client=self.genai_client,
            model_name=self.model_name,
        )
        self.reasoner = InvestigationReasoner(
            fraud_kb=self.fraud_kb,
            rule_repo=self.rule_repo,
            genai_client=self.genai_client,
            model_name=self.model_name,
        )
        self.investigation_engine = AutonomousInvestigationEngine(
            sql_generator=self.sql_generator,
            query_executor=self.query_executor,
            reasoner=self.reasoner,
            guardrails=self.guardrails,
            rule_repo=self.rule_repo,
        )
        self.report_generator = ReportGenerator(query_executor=self.query_executor)

    def _init_genai_client(self) -> Optional[GenAIClient]:
        api_key = os.environ.get("GEMINI_API_KEY")
        use_vertex = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI", "false").lower() == "true"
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
            sql=sql,
            user_question="context_enrichment",
            request_limit=50,
            mask_pii=True,
        )
        return rows

    def process_request(self, request: CopilotRequest) -> CopilotResponse:
        t_start = time.perf_counter()
        session_id = request.session_id or "default"
        question = request.question.strip()
        principal = self.guardrails.resolve_user(user_id=request.user_id, role=request.user_role)

        # 1. Prompt Injection Guardrail
        sec_check = self.guardrails.validate_user_input(question)
        if not sec_check.is_safe:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id,
                    user_id=principal.user_id,
                    user_role=principal.role,
                    user_question=question,
                    reasoning_steps=[f"Blocked by PromptInjectionGuard: {sec_check.category}"],
                    final_response=sec_check.reason or "Request blocked by security guardrails.",
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="blocked",
                    status="BLOCKED",
                    latency=LatencyMetrics(total_time_ms=total_ms),
                )
            )
            return CopilotResponse(
                status="BLOCKED",
                intent="SECURITY_BLOCKED",
                user_question=question,
                business_summary="Request blocked by Copilot security guardrails.",
                error_message=sec_check.reason,
                audit_id=audit.audit_id,
                trace_id=trace.trace_id,
                execution_time_ms=total_ms,
            )

        # 2. Memory + Context Engine Resolution
        t_ctx_start = time.perf_counter()
        sess = self.memory.get_session(session_id)
        ui_ctx = request.ui_context or UIContextInput(
            page_type=sess.active_page_type if sess.active_page_type in (
                "standalone", "alert_details", "investigation", "customer_profile", "transaction_timeline", "case_management"
            ) else "standalone",
            alert_id=sess.active_alert_id,
            customer_id=sess.active_customer_id,
        )
        # If UI explicitly sent alert/customer, persist it in session memory
        shared_ctx = self.context_engine.build_context(ui_context=ui_ctx, question=question)
        self.memory.update_entities(
            session_id=session_id,
            alert_id=shared_ctx.alert.alert_id,
            customer_id=shared_ctx.customer.customer_id,
            page_type=shared_ctx.page_type,
        )
        retrieval_ms = round((time.perf_counter() - t_ctx_start) * 1000, 2)

        # Conversation history formatting
        history_str = "\n".join(
            f"{m.role.title()}: {m.content}" for m in request.conversation_history[-10:]
        ) or self.memory.format_history(session_id)

        # 3. Planning
        t_plan_start = time.perf_counter()
        plan = self.planner.plan(question, shared_ctx, conversation_history=history_str)
        planning_ms = round((time.perf_counter() - t_plan_start) * 1000, 2)

        self.memory.append_turn(session_id, "user", question, intent=plan.intent)

        # Handle Clarification
        if plan.intent == "CLARIFICATION" or plan.is_ambiguous:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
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
                execution_time_ms=total_ms,
            )

        # Handle Direct Knowledge / Capabilities Response
        if plan.intent in ("DIRECT_ANSWER", "KNOWLEDGE_EXPLANATION") and plan.direct_response:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            resp_text = self.guardrails.mask_text(plan.direct_response)
            self.memory.append_turn(session_id, "assistant", resp_text, intent=plan.intent)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id,
                    user_id=principal.user_id,
                    user_role=principal.role,
                    mode=shared_ctx.mode,
                    page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id,
                    customer_id=shared_ctx.customer.customer_id,
                    user_question=question,
                    generated_plan=plan.steps or [plan.reasoning],
                    reasoning_steps=[plan.reasoning],
                    final_response=resp_text,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation=plan.intent.lower(),
                    mode=shared_ctx.mode,
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, total_time_ms=total_ms),
                )
            )
            return CopilotResponse(
                status="DIRECT_RESPONSE",
                intent=plan.intent,
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary=resp_text,
                result_highlights=["Knowledge & Policy Intelligence", "No database scan required"],
                context_snapshot=shared_ctx,
                audit_id=audit.audit_id,
                trace_id=trace.trace_id,
                execution_time_ms=total_ms,
            )

        # Handle Autonomous Investigation
        if plan.intent == "AUTONOMOUS_INVESTIGATION":
            auth_act = self.guardrails.authorize_action(principal, "investigate")
            if not auth_act.allowed:
                return CopilotResponse(
                    status="BLOCKED",
                    intent="AUTONOMOUS_INVESTIGATION",
                    mode=shared_ctx.mode,
                    page_type=shared_ctx.page_type,
                    user_question=question,
                    business_summary=auth_act.reason or "Unauthorized to run investigations.",
                    error_message=auth_act.reason,
                )

            t_inv_start = time.perf_counter()
            inv_out = self.investigation_engine.investigate(
                context=shared_ctx, question=question, principal=principal
            )
            inv_ms = round((time.perf_counter() - t_inv_start) * 1000, 2)
            findings: InvestigationFindings = inv_out["findings"]
            token_usage = inv_out["token_usage"]
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)

            audited_queries = [
                AuditedQuery(
                    sql=q.sql,
                    status=q.status,
                    tables_accessed=q.tables_accessed,
                    rows_returned=q.rows_returned,
                    execution_time_ms=q.execution_time_ms,
                    error=q.error,
                )
                for q in findings.queries_executed
            ]
            tables_accessed = sorted({t for q in findings.queries_executed for t in q.tables_accessed})
            query_exec_ms = round(sum(q.execution_time_ms for q in findings.queries_executed), 2)

            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id,
                    user_id=principal.user_id,
                    user_role=principal.role,
                    mode=shared_ctx.mode,
                    page_type=shared_ctx.page_type,
                    alert_id=findings.alert_id,
                    customer_id=findings.customer_id,
                    user_question=question,
                    generated_plan=plan.steps,
                    generated_queries=audited_queries,
                    data_retrieved=inv_out.get("collected_rows", []),
                    reasoning_steps=findings.reasoning_steps,
                    findings=findings.model_dump(),
                    final_response=findings.executive_summary,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="autonomous_investigation",
                    mode=shared_ctx.mode,
                    cost=CostMetrics(
                        tokens_used=token_usage.get("total_tokens", 0),
                        prompt_tokens=token_usage.get("prompt_tokens", 0),
                        completion_tokens=token_usage.get("completion_tokens", 0),
                    ),
                    latency=LatencyMetrics(
                        planning_time_ms=planning_ms,
                        retrieval_time_ms=retrieval_ms,
                        query_execution_time_ms=query_exec_ms,
                        total_time_ms=total_ms,
                    ),
                    investigation=InvestigationTelemetry(
                        number_of_queries_generated=len(findings.queries_executed),
                        number_of_tables_accessed=len(tables_accessed),
                        tables_accessed=tables_accessed,
                        investigation_duration_ms=inv_ms,
                        confidence_score=findings.confidence_level.score,
                    ),
                )
            )
            self.memory.update_entities(session_id, investigation_id=findings.investigation_id)
            self.memory.append_turn(session_id, "assistant", findings.executive_summary, intent="AUTONOMOUS_INVESTIGATION")

            highlights = [
                f"Recommendation: {findings.final_recommendation}",
                f"{findings.confidence_level.label}: {findings.confidence_level.score}% ({findings.confidence_level.level})",
                f"Risk Indicators: {len(findings.risk_indicators)} | Contradictory: {len(findings.contradictory_evidence)}",
            ]
            return CopilotResponse(
                status="SUCCESS",
                intent="AUTONOMOUS_INVESTIGATION",
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary=findings.executive_summary,
                result_highlights=highlights,
                detailed_data=inv_out.get("collected_rows", [])[:25],
                data_columns=list(inv_out["collected_rows"][0].keys()) if inv_out.get("collected_rows") else [],
                generated_sql=findings.queries_executed[0].sql if (request.include_sql and findings.queries_executed) else None,
                investigation_findings=findings,
                confidence=findings.confidence_level,
                context_snapshot=shared_ctx,
                audit_id=audit.audit_id,
                trace_id=trace.trace_id,
                execution_time_ms=total_ms,
                rows_count=len(inv_out.get("collected_rows", [])),
                tables_accessed=tables_accessed,
            )

        # Handle Reporting
        if plan.intent == "REPORT_GENERATION":
            auth_rep = self.guardrails.authorize_action(principal, "report")
            if not auth_rep.allowed:
                return CopilotResponse(
                    status="BLOCKED",
                    intent="REPORT_GENERATION",
                    mode=shared_ctx.mode,
                    page_type=shared_ctx.page_type,
                    user_question=question,
                    business_summary=auth_rep.reason or "Unauthorized to generate reports.",
                    error_message=auth_rep.reason,
                )
            rtype = plan.report_type or "weekly"
            report = self.report_generator.generate(
                report_type=rtype,
                context=shared_ctx,
                customer_id=shared_ctx.customer.customer_id,
                principal=principal,
            )
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id,
                    user_id=principal.user_id,
                    user_role=principal.role,
                    mode=shared_ctx.mode,
                    page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id,
                    customer_id=shared_ctx.customer.customer_id,
                    user_question=question,
                    generated_plan=plan.steps,
                    generated_queries=[AuditedQuery(sql=s, status="EXECUTED") for s in report.queries_executed],
                    findings=report.model_dump(),
                    final_response=report.executive_summary,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation=f"report_{rtype}",
                    mode=shared_ctx.mode,
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, total_time_ms=total_ms),
                    investigation=InvestigationTelemetry(number_of_queries_generated=len(report.queries_executed)),
                )
            )
            self.memory.append_turn(session_id, "assistant", report.executive_summary, intent="REPORT_GENERATION")
            return CopilotResponse(
                status="SUCCESS",
                intent="REPORT_GENERATION",
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary=report.executive_summary,
                result_highlights=[report.title, f"Sections: {len(report.sections)}", f"Recommendations: {len(report.recommendations)}"],
                report=report,
                context_snapshot=shared_ctx,
                audit_id=audit.audit_id,
                trace_id=trace.trace_id,
                execution_time_ms=total_ms,
            )

        # Default: Dynamic BigQuery Analytical / Context Query
        try:
            allowed_tables = self.guardrails.allowed_tables(principal)
            generated_sql, sql_tokens = self.sql_generator.generate(
                question=question,
                context=shared_ctx,
                conversation_history=history_str,
                allowed_tables=allowed_tables,
            )

            t_q_start = time.perf_counter()
            try:
                rows, validation, metric = self.query_executor.execute_readonly_query(
                    sql=generated_sql,
                    user_question=question,
                    request_limit=request.max_rows or 100,
                    principal=principal,
                    mask_pii=True,
                )
            except PermissionError:
                raise
            except Exception as exec_err:
                healed = self.sql_generator.repair_sql(
                    failed_sql=generated_sql,
                    error_message=str(exec_err),
                    question=question,
                    context=shared_ctx,
                    allowed_tables=allowed_tables,
                )
                if healed and healed.strip() != generated_sql.strip():
                    rows, validation, metric = self.query_executor.execute_readonly_query(
                        sql=healed,
                        user_question=question,
                        request_limit=request.max_rows or 100,
                        principal=principal,
                        mask_pii=True,
                    )
                else:
                    raise exec_err
            query_ms = round((time.perf_counter() - t_q_start) * 1000, 2)

            t_syn_start = time.perf_counter()
            synthesis, syn_tokens = self.reasoner.synthesize_query_results(
                question=question,
                sql=validation.sanitized_sql,
                rows=rows,
                conversation_context=history_str,
            )
            syn_ms = round((time.perf_counter() - t_syn_start) * 1000, 2)
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)

            summary_text = self.guardrails.mask_text(synthesis.get("business_summary", "Query completed successfully."))
            highlights = [self.guardrails.mask_text(h) for h in synthesis.get("result_highlights", [])]
            cols = list(rows[0].keys()) if rows else []

            p_tok = sql_tokens.get("prompt_tokens", 0) + syn_tokens.get("prompt_tokens", 0)
            c_tok = sql_tokens.get("completion_tokens", 0) + syn_tokens.get("completion_tokens", 0)
            tot_tok = sql_tokens.get("total_tokens", 0) + syn_tokens.get("total_tokens", 0)

            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id,
                    user_id=principal.user_id,
                    user_role=principal.role,
                    mode=shared_ctx.mode,
                    page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id,
                    customer_id=shared_ctx.customer.customer_id,
                    user_question=question,
                    generated_plan=plan.steps,
                    generated_queries=[
                        AuditedQuery(
                            sql=validation.sanitized_sql,
                            status="EXECUTED",
                            tables_accessed=validation.tables_accessed,
                            rows_returned=len(rows),
                            execution_time_ms=metric.execution_time_ms,
                        )
                    ],
                    data_retrieved=rows[:20],
                    reasoning_steps=[plan.reasoning],
                    final_response=summary_text,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="database_query",
                    mode=shared_ctx.mode,
                    cost=CostMetrics(tokens_used=tot_tok, prompt_tokens=p_tok, completion_tokens=c_tok),
                    latency=LatencyMetrics(
                        planning_time_ms=planning_ms,
                        retrieval_time_ms=retrieval_ms,
                        query_execution_time_ms=query_ms,
                        response_generation_time_ms=syn_ms,
                        total_time_ms=total_ms,
                    ),
                    investigation=InvestigationTelemetry(
                        number_of_queries_generated=1,
                        number_of_tables_accessed=len(validation.tables_accessed),
                        tables_accessed=validation.tables_accessed,
                    ),
                )
            )
            self.memory.append_turn(session_id, "assistant", summary_text, intent="DATABASE_QUERY")

            return CopilotResponse(
                status="SUCCESS",
                intent="DATABASE_QUERY",
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary=summary_text,
                result_highlights=highlights,
                detailed_data=rows,
                data_columns=cols,
                generated_sql=validation.sanitized_sql if request.include_sql else None,
                context_snapshot=shared_ctx,
                audit_id=audit.audit_id,
                trace_id=trace.trace_id,
                execution_time_ms=total_ms,
                rows_count=len(rows),
                tables_accessed=validation.tables_accessed,
                bytes_processed=metric.bytes_processed,
            )

        except PermissionError as exc:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return CopilotResponse(
                status="ERROR",
                intent="DATABASE_QUERY",
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary="Query safety or authorization check failed.",
                error_message=str(exc),
                execution_time_ms=total_ms,
            )
        except Exception as exc:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            logger.error(f"Copilot error for '{question}': {exc}")
            return CopilotResponse(
                status="ERROR",
                intent="DATABASE_QUERY",
                mode=shared_ctx.mode,
                page_type=shared_ctx.page_type,
                user_question=question,
                business_summary="An error occurred while analyzing the data. Please verify your query parameters.",
                error_message=str(exc),
                execution_time_ms=total_ms,
            )


_copilot_service_instance: Optional[FraudCopilotService] = None


def get_copilot_service() -> FraudCopilotService:
    global _copilot_service_instance
    if _copilot_service_instance is None:
        _copilot_service_instance = FraudCopilotService()
    return _copilot_service_instance
