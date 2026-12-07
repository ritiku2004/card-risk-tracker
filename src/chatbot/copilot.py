"""
src/chatbot/copilot.py
Main Fraud Investigation Copilot orchestrator.
Wires Guardrails, Context, Memory, Planning, Dynamic SQL, Autonomous Investigation,
Reporting, Audit Trail, Step Traces, and Cost/Latency Metrics.
"""

import logging
import os
import time
from typing import Any, Dict, List, Literal, Optional
from google.genai import Client as GenAIClient
from pydantic import BaseModel, Field

from src.chatbot.charts import (
    ChartSeries,
    ChartSpec,
    build_charts_for_investigation,
    build_charts_for_report,
    build_charts_for_rows,
)
from src.chatbot.context import ContextEngine, SharedInvestigationContext, UIContextInput
from src.chatbot.guardrails import PIIMasker, PromptInjectionGuard
from src.chatbot.investigation import (
    AutonomousInvestigationEngine,
    ExecutionPlanner,
    InvestigationConfidence,
    InvestigationFindings,
    StepTrace,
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
    for env_key in ("GOOGLE_CLOUD_REGION", "GOOGLE_CLOUD_LOCATION", "VERTEXAI_LOCATION", "GCP_REGION", "CLOUD_ML_REGION"):
        val = os.environ.get(env_key)
        if val and val.strip():
            return val.strip()
    return "asia-south1"


def load_chatbot_model_name() -> str:
    try:
        import yaml
        with open("config/agent_config.yaml", "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        model = config.get("analyst_chatbot", {}).get("model")
        if isinstance(model, str) and model.strip():
            return model.strip()
    except Exception:
        pass
    return "gemini-3.5-flash"


def _estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    return round((prompt_tokens / 1_000_000.0) * 0.15 + (completion_tokens / 1_000_000.0) * 0.60, 6)


class CopilotChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CopilotClarificationOption(BaseModel):
    label: str
    value: str
    description: Optional[str] = None


class CopilotResponseMetrics(BaseModel):
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    planning_time_ms: float = 0.0
    retrieval_time_ms: float = 0.0
    query_execution_time_ms: float = 0.0
    response_generation_time_ms: float = 0.0
    total_time_ms: float = 0.0
    queries_generated: int = 0
    tables_accessed_count: int = 0
    bytes_processed: Optional[int] = None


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
    charts: List[ChartSpec] = Field(default_factory=list)
    generated_sql: Optional[str] = None
    clarification_question: Optional[str] = None
    clarification_options: List[CopilotClarificationOption] = Field(default_factory=list)
    investigation_findings: Optional[InvestigationFindings] = None
    confidence: Optional[InvestigationConfidence] = None
    report: Optional[CopilotReport] = None
    step_traces: List[StepTrace] = Field(default_factory=list)
    metrics: CopilotResponseMetrics = Field(default_factory=CopilotResponseMetrics)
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
        model_name: str = "gemini-3.5-flash",
    ):
        self.query_executor = query_executor or ReadOnlyQueryExecutor()
        self.schema_repo = schema_repo or get_schema_repository()
        self.fraud_kb = fraud_kb or get_fraud_knowledge_base()
        self.rule_repo = rule_repo or get_rule_intelligence_repository()
        self.audit_store = AuditTrailStore()
        self.observability = ObservabilityTracker()
        self.memory = ConversationMemoryStore()

        self.region = resolve_region()
        chosen = os.environ.get("GEMINI_MODEL") or load_chatbot_model_name() or model_name
        self.model_name = chosen
        self.genai_client = self._init_genai_client()

        self.context_engine = ContextEngine()
        self.planner = ExecutionPlanner(
            fraud_kb=self.fraud_kb, rule_repo=self.rule_repo,
            genai_client=self.genai_client, model_name=self.model_name,
        )
        self.sql_generator = DynamicSQLGenerator(
            schema_repo=self.schema_repo, genai_client=self.genai_client, model_name=self.model_name
        )
        self.investigation_engine = AutonomousInvestigationEngine(
            sql_generator=self.sql_generator, query_executor=self.query_executor,
            genai_client=self.genai_client, model_name=self.model_name,
        )
        self.report_generator = ReportGenerator(
            query_executor=self.query_executor,
            sql_generator=self.sql_generator,
        )

    def _init_genai_client(self) -> Optional[GenAIClient]:
        api_key = os.environ.get("GEMINI_API_KEY")
        use_vertex_env = os.environ.get("GOOGLE_GENAI_USE_VERTEXAI")
        bq_client_live = getattr(self.query_executor.warehouse_client, "client", None) is not None
        use_vertex = (use_vertex_env.lower() == "true") if use_vertex_env is not None else bq_client_live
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

    def _build_history_str(self, session_id: str, client_history: List[CopilotChatMessage]) -> str:
        sess = self.memory.get_session(session_id)
        if sess.turns:
            if not client_history:
                return self.memory.format_history(session_id)
            client_users = [m.content.strip() for m in client_history if m.role == "user"]
            mem_users = [t.content.strip() for t in sess.turns if t.role == "user"]
            if client_users and mem_users[-len(client_users) :] == client_users:
                return self.memory.format_history(session_id)
        return "\n".join(f"{m.role.title()}: {m.content}" for m in client_history[-10:])

    @staticmethod
    def _summarize_query_context(sql: str, rows: List[Dict[str, Any]]) -> str:
        parts = [f"SQL: {' '.join(sql.split())[:700]}"]
        if rows:
            preferred = ("customer_id", "full_name", "alert_id", "rule_id", "merchant_id", "txn_id", "dispute_id")
            cols = [c for c in preferred if c in rows[0]] or list(rows[0].keys())[:4]
            samples = [
                ", ".join(f"{c}={r.get(c)}" for c in cols if r.get(c) is not None)
                for r in rows[:15]
            ]
            samples = [s for s in samples if s]
            if samples:
                parts.append(f"Rows ({len(rows)}): " + " | ".join(samples))
        return " ; ".join(parts)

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
                    session_id=session_id, user_question=question,
                    reasoning_steps=[f"Blocked by PromptInjectionGuard: {sec.category}"],
                    final_response=sec.reason or "Blocked by prompt security guardrails.",
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(operation="blocked", status="BLOCKED", latency=LatencyMetrics(total_time_ms=total_ms))
            )
            return CopilotResponse(
                status="BLOCKED", intent="SECURITY_BLOCKED", user_question=question,
                business_summary="Request blocked by Copilot security guardrails.", error_message=sec.reason,
                step_traces=[StepTrace(step_number=1, step_name="Security Guardrail", status="FAILED", summary=sec.reason or "Blocked")],
                metrics=CopilotResponseMetrics(total_time_ms=total_ms),
                audit_id=audit.audit_id, trace_id=trace.trace_id, execution_time_ms=total_ms,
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

        history_str = self._build_history_str(session_id, request.conversation_history)

        # 3. Planning
        t_plan = time.perf_counter()
        plan = self.planner.plan(question, shared_ctx, conversation_history=history_str)
        planning_ms = round((time.perf_counter() - t_plan) * 1000, 2)
        self.memory.append_turn(session_id, "user", question, intent=plan.intent)

        if plan.intent == "CLARIFICATION" or plan.is_ambiguous:
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            msg = plan.clarification_question or "Please clarify the target entity."
            self.memory.append_turn(session_id, "assistant", msg, intent="CLARIFICATION")
            return CopilotResponse(
                status="CLARIFICATION_NEEDED", intent="CLARIFICATION", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=msg,
                clarification_question=msg,
                clarification_options=[CopilotClarificationOption(**o) for o in plan.clarification_options],
                step_traces=[StepTrace(step_number=1, step_name="Intent & Disambiguation", summary=plan.reasoning, duration_ms=planning_ms)],
                metrics=CopilotResponseMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, total_time_ms=total_ms),
                context_snapshot=shared_ctx, execution_time_ms=total_ms,
            )

        if plan.intent in ("DIRECT_ANSWER", "KNOWLEDGE_EXPLANATION", "OUT_OF_SCOPE") and (
            plan.direct_response or plan.intent == "OUT_OF_SCOPE"
        ):
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            raw_resp = plan.direct_response or (
                "I can only assist with credit-card fraud, risk analytics, and investigations on this platform."
            )
            resp_text = PIIMasker.mask_text(raw_resp)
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
                step_traces=[StepTrace(step_number=1, step_name="Knowledge Resolution", summary=plan.reasoning, duration_ms=planning_ms)],
                metrics=CopilotResponseMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, total_time_ms=total_ms),
                context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id, execution_time_ms=total_ms,
            )

        if plan.intent == "AUTONOMOUS_INVESTIGATION":
            t_inv = time.perf_counter()
            inv_out = self.investigation_engine.investigate(context=shared_ctx, question=question)
            inv_ms = round((time.perf_counter() - t_inv) * 1000, 2)
            findings: InvestigationFindings = inv_out["findings"]
            token_usage = inv_out["token_usage"]
            p_tok = token_usage.get("prompt_tokens", 0) + plan.token_usage.get("prompt_tokens", 0)
            c_tok = token_usage.get("completion_tokens", 0) + plan.token_usage.get("completion_tokens", 0)
            tot_tok = token_usage.get("total_tokens", 0) + plan.token_usage.get("total_tokens", 0)
            est_cost = _estimate_cost_usd(p_tok, c_tok)
            total_ms = round((time.perf_counter() - t_start) * 1000, 2)

            tables = sorted({t for q in findings.queries_executed for t in q.tables_accessed})
            query_ms = round(sum(q.execution_time_ms for q in findings.queries_executed), 2)
            syn_ms = round(sum(s.duration_ms for s in findings.step_traces if s.step_number in (5, 6)), 2)

            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                    alert_id=findings.alert_id, customer_id=findings.customer_id, user_question=question,
                    generated_plan=plan.steps,
                    generated_queries=[
                        AuditedQuery(sql=q.sql, status=q.status, tables_accessed=q.tables_accessed, rows_returned=q.rows_returned, execution_time_ms=q.execution_time_ms, error=q.error)
                        for q in findings.queries_executed
                    ],
                    data_retrieved=[],
                    reasoning_steps=findings.reasoning_steps,
                    findings=findings.model_dump(),
                    final_response=findings.executive_summary,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="autonomous_investigation", mode=shared_ctx.mode,
                    cost=CostMetrics(tokens_used=tot_tok, prompt_tokens=p_tok, completion_tokens=c_tok, estimated_cost_usd=est_cost),
                    latency=LatencyMetrics(
                        planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms,
                        query_execution_time_ms=query_ms, response_generation_time_ms=syn_ms, total_time_ms=total_ms,
                    ),
                    investigation=InvestigationTelemetry(
                        number_of_queries_generated=len(findings.queries_executed),
                        number_of_tables_accessed=len(tables), tables_accessed=tables,
                        investigation_duration_ms=inv_ms, confidence_score=findings.confidence_level.score,
                    ),
                )
            )
            self.memory.update_entities(session_id, investigation_id=findings.investigation_id)
            self.memory.append_turn(session_id, "assistant", findings.executive_summary, intent="AUTONOMOUS_INVESTIGATION")
            resp_metrics = CopilotResponseMetrics(
                tokens_used=tot_tok, prompt_tokens=p_tok, completion_tokens=c_tok, estimated_cost_usd=est_cost,
                planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms,
                query_execution_time_ms=query_ms, response_generation_time_ms=syn_ms, total_time_ms=total_ms,
                queries_generated=len(findings.queries_executed), tables_accessed_count=len(tables),
            )
            charts = build_charts_for_investigation(findings)
            return CopilotResponse(
                status="SUCCESS", intent="AUTONOMOUS_INVESTIGATION", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=findings.executive_summary,
                result_highlights=[], detailed_data=[], data_columns=[], charts=charts, generated_sql=None,
                investigation_findings=findings, confidence=findings.confidence_level,
                step_traces=findings.step_traces, metrics=resp_metrics,
                context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id,
                execution_time_ms=total_ms,
                rows_count=sum(q.rows_returned for q in findings.queries_executed),
                tables_accessed=tables,
            )

        if plan.intent == "REPORT_GENERATION":
            rtype = plan.report_type or "weekly"
            t_rep = time.perf_counter()
            report = self.report_generator.generate(
                report_type=rtype,
                context=shared_ctx,
                user_question=question,
                conversation_history=history_str,
            )
            rep_ms = round((time.perf_counter() - t_rep) * 1000, 2)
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
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, query_execution_time_ms=rep_ms, total_time_ms=total_ms),
                    investigation=InvestigationTelemetry(number_of_queries_generated=len(report.queries_executed)),
                )
            )
            rep_ctx_note = (
                "SQL: " + " | ".join(" ".join(q.split()) for q in report.queries_executed[:3])
                if report.queries_executed else None
            )
            self.memory.append_turn(
                session_id, "assistant", report.executive_summary, intent="REPORT_GENERATION", context_note=rep_ctx_note
            )
            charts = build_charts_for_report(report, question=question)
            return CopilotResponse(
                status="SUCCESS", intent="REPORT_GENERATION", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=report.executive_summary,
                result_highlights=[report.title, f"Sections: {len(report.sections)}", f"Recommendations: {len(report.recommendations)}"],
                charts=charts,
                report=report,
                step_traces=[
                    StepTrace(step_number=1, step_name="Report Planning", summary=plan.reasoning, duration_ms=planning_ms),
                    StepTrace(step_number=2, step_name="Data Aggregation & Formatting", summary=f"Executed {len(report.queries_executed)} query(ies) for {rtype} report.", duration_ms=rep_ms),
                ],
                metrics=CopilotResponseMetrics(
                    planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms,
                    query_execution_time_ms=rep_ms, total_time_ms=total_ms,
                    queries_generated=len(report.queries_executed),
                ),
                context_snapshot=shared_ctx, audit_id=audit.audit_id, trace_id=trace.trace_id, execution_time_ms=total_ms,
            )

        # Default: Dynamic SQL Data Query
        try:
            t_sql = time.perf_counter()
            generated_sql, sql_tokens = self.sql_generator.generate(question=question, context=shared_ctx, conversation_history=history_str)
            sql_gen_ms = round((time.perf_counter() - t_sql) * 1000, 2)

            t_q = time.perf_counter()
            repair_tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            try:
                rows, validation, metric = self.query_executor.execute_readonly_query(
                    sql=generated_sql, user_question=question, request_limit=request.max_rows or 100, mask_pii=True
                )
            except PermissionError:
                raise
            except Exception as exec_err:
                healed, repair_tokens = self.sql_generator.repair_sql(generated_sql, str(exec_err), question, shared_ctx)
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

            p_tok = sql_tokens.get("prompt_tokens", 0) + repair_tokens.get("prompt_tokens", 0) + syn_tokens.get("prompt_tokens", 0)
            c_tok = sql_tokens.get("completion_tokens", 0) + repair_tokens.get("completion_tokens", 0) + syn_tokens.get("completion_tokens", 0)
            tot_tok = sql_tokens.get("total_tokens", 0) + repair_tokens.get("total_tokens", 0) + syn_tokens.get("total_tokens", 0)
            est_cost = _estimate_cost_usd(p_tok, c_tok)

            step_traces = [
                StepTrace(step_number=1, step_name="Context & Intent Planning", summary=f"Mode={shared_ctx.mode} | {plan.reasoning}", duration_ms=planning_ms + retrieval_ms),
                StepTrace(step_number=2, step_name="Dynamic SQL Generation", summary="Compiled schema-driven BigQuery SQL from schema_context.yaml.", duration_ms=sql_gen_ms, details=[validation.sanitized_sql]),
                StepTrace(step_number=3, step_name="Read-Only Validation & Execution", summary=f"Returned {len(rows)} row(s) from {', '.join(validation.tables_accessed) or 'BigQuery'}.", duration_ms=query_ms),
                StepTrace(step_number=4, step_name="PII Masking & Synthesis", summary="Masked sensitive columns and synthesized business summary.", duration_ms=syn_ms),
            ]

            audit = self.audit_store.record(
                InvestigationAuditRecord(
                    session_id=session_id, mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                    alert_id=shared_ctx.alert.alert_id, customer_id=shared_ctx.customer.customer_id,
                    user_question=question, generated_plan=plan.steps,
                    generated_queries=[AuditedQuery(sql=validation.sanitized_sql, status="EXECUTED", tables_accessed=validation.tables_accessed, rows_returned=len(rows), execution_time_ms=metric.execution_time_ms)],
                    data_retrieved=rows[:20], reasoning_steps=[s.summary for s in step_traces], final_response=summary_text,
                )
            )
            trace = self.observability.record_trace(
                CopilotTraceMetric(
                    operation="database_query", mode=shared_ctx.mode,
                    cost=CostMetrics(tokens_used=tot_tok, prompt_tokens=p_tok, completion_tokens=c_tok, estimated_cost_usd=est_cost),
                    latency=LatencyMetrics(planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms, query_execution_time_ms=query_ms, response_generation_time_ms=syn_ms, total_time_ms=total_ms),
                    investigation=InvestigationTelemetry(number_of_queries_generated=1, number_of_tables_accessed=len(validation.tables_accessed), tables_accessed=validation.tables_accessed),
                )
            )
            self.memory.append_turn(
                session_id,
                "assistant",
                summary_text,
                intent="DATABASE_QUERY",
                context_note=self._summarize_query_context(validation.sanitized_sql, rows),
            )
            resp_metrics = CopilotResponseMetrics(
                tokens_used=tot_tok, prompt_tokens=p_tok, completion_tokens=c_tok, estimated_cost_usd=est_cost,
                planning_time_ms=planning_ms, retrieval_time_ms=retrieval_ms,
                query_execution_time_ms=query_ms, response_generation_time_ms=syn_ms, total_time_ms=total_ms,
                queries_generated=1, tables_accessed_count=len(validation.tables_accessed), bytes_processed=metric.bytes_processed,
            )
            charts = build_charts_for_rows(question, rows)
            return CopilotResponse(
                status="SUCCESS", intent="DATABASE_QUERY", mode=shared_ctx.mode, page_type=shared_ctx.page_type,
                user_question=question, business_summary=summary_text, result_highlights=highlights,
                detailed_data=rows, data_columns=list(rows[0].keys()) if rows else [],
                charts=charts,
                generated_sql=validation.sanitized_sql if request.include_sql else None,
                step_traces=step_traces, metrics=resp_metrics,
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
