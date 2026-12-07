"""
src/chatbot/tracking.py
Session Memory, Investigation Audit Trail, and Observability Metrics (cost, latency, investigation).
"""

import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4
from pydantic import BaseModel, Field

from src.chatbot.guardrails import PIIMasker


# --- Conversation & Entity Memory ---
class MemoryTurn(BaseModel):
    role: str
    content: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    intent: Optional[str] = None
    context_note: Optional[str] = None


class SessionMemory(BaseModel):
    session_id: str
    turns: List[MemoryTurn] = Field(default_factory=list)
    active_alert_id: Optional[str] = None
    active_customer_id: Optional[str] = None
    active_page_type: str = "standalone"
    last_investigation_id: Optional[str] = None


class ConversationMemoryStore:
    def __init__(self, max_turns: int = 30):
        self._lock = threading.Lock()
        self._sessions: Dict[str, SessionMemory] = {}
        self._max_turns = max_turns

    def get_session(self, session_id: str) -> SessionMemory:
        with self._lock:
            return self._sessions.setdefault(session_id, SessionMemory(session_id=session_id))

    def append_turn(
        self,
        session_id: str,
        role: str,
        content: str,
        intent: Optional[str] = None,
        context_note: Optional[str] = None,
    ) -> None:
        with self._lock:
            sess = self._sessions.setdefault(session_id, SessionMemory(session_id=session_id))
            sess.turns.append(
                MemoryTurn(
                    role=role,
                    content=content[:4000],
                    intent=intent,
                    context_note=context_note[:2000] if context_note else None,
                )
            )
            if len(sess.turns) > self._max_turns:
                sess.turns = sess.turns[-self._max_turns :]

    def update_entities(
        self,
        session_id: str,
        alert_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        page_type: Optional[str] = None,
        investigation_id: Optional[str] = None,
    ) -> None:
        with self._lock:
            sess = self._sessions.setdefault(session_id, SessionMemory(session_id=session_id))
            if alert_id:
                sess.active_alert_id = alert_id
            if customer_id:
                sess.active_customer_id = customer_id
            if page_type:
                sess.active_page_type = page_type
            if investigation_id:
                sess.last_investigation_id = investigation_id

    def format_history(self, session_id: str, limit: int = 10) -> str:
        sess = self.get_session(session_id)
        lines: List[str] = []
        for t in sess.turns[-limit:]:
            line = f"{t.role.title()}: {t.content}"
            if t.context_note:
                line += f"\n[Query Context: {t.context_note}]"
            lines.append(line)
        return "\n".join(lines)


# --- Investigation Audit Trail ---
class AuditedQuery(BaseModel):
    sql: str
    status: str
    tables_accessed: List[str] = Field(default_factory=list)
    rows_returned: int = 0
    execution_time_ms: float = 0.0
    error: Optional[str] = None


class InvestigationAuditRecord(BaseModel):
    audit_id: str = Field(default_factory=lambda: f"AUD-{uuid4().hex[:10]}")
    timestamp_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    session_id: Optional[str] = None
    mode: str = "standalone"
    page_type: str = "standalone"
    alert_id: Optional[str] = None
    customer_id: Optional[str] = None
    user_question: str
    generated_plan: List[str] = Field(default_factory=list)
    generated_queries: List[AuditedQuery] = Field(default_factory=list)
    data_retrieved: List[Dict[str, Any]] = Field(default_factory=list)
    reasoning_steps: List[str] = Field(default_factory=list)
    findings: Dict[str, Any] = Field(default_factory=dict)
    final_response: str = ""


class AuditTrailStore:
    def __init__(self, max_records: int = 500):
        self._lock = threading.Lock()
        self._records: List[InvestigationAuditRecord] = []
        self._max_records = max_records

    def record(self, entry: InvestigationAuditRecord) -> InvestigationAuditRecord:
        sanitized = entry.model_copy(
            update={
                "user_question": PIIMasker.mask_text(entry.user_question),
                "data_retrieved": PIIMasker.mask_rows(entry.data_retrieved[:20]),
                "final_response": PIIMasker.mask_text(entry.final_response),
            }
        )
        with self._lock:
            self._records.insert(0, sanitized)
            self._records = self._records[: self._max_records]
        return sanitized

    def list_records(
        self, limit: int = 50, alert_id: Optional[str] = None, customer_id: Optional[str] = None
    ) -> List[InvestigationAuditRecord]:
        with self._lock:
            items = self._records
            if alert_id:
                items = [r for r in items if r.alert_id == alert_id]
            if customer_id:
                items = [r for r in items if r.customer_id == customer_id]
            return items[:limit]

    def get_record(self, audit_id: str) -> Optional[InvestigationAuditRecord]:
        with self._lock:
            return next((r for r in self._records if r.audit_id == audit_id), None)


# --- Observability & Monitoring ---
class CostMetrics(BaseModel):
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0


class LatencyMetrics(BaseModel):
    planning_time_ms: float = 0.0
    query_execution_time_ms: float = 0.0
    retrieval_time_ms: float = 0.0
    response_generation_time_ms: float = 0.0
    total_time_ms: float = 0.0


class InvestigationTelemetry(BaseModel):
    number_of_queries_generated: int = 0
    number_of_tables_accessed: int = 0
    tables_accessed: List[str] = Field(default_factory=list)
    investigation_duration_ms: float = 0.0
    confidence_score: Optional[int] = None


class CopilotTraceMetric(BaseModel):
    trace_id: str = Field(default_factory=lambda: f"TRC-{uuid4().hex[:10]}")
    timestamp_utc: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    operation: str = "chat"
    mode: str = "standalone"
    status: str = "SUCCESS"
    cost: CostMetrics = Field(default_factory=CostMetrics)
    latency: LatencyMetrics = Field(default_factory=LatencyMetrics)
    investigation: InvestigationTelemetry = Field(default_factory=InvestigationTelemetry)


class ObservabilityTracker:
    def __init__(self, max_traces: int = 500):
        self._lock = threading.Lock()
        self._traces: List[CopilotTraceMetric] = []
        self._max_traces = max_traces

    def record_trace(self, trace: CopilotTraceMetric) -> CopilotTraceMetric:
        if trace.cost.estimated_cost_usd == 0.0 and (trace.cost.prompt_tokens or trace.cost.completion_tokens):
            trace.cost.estimated_cost_usd = round(
                (trace.cost.prompt_tokens / 1_000_000.0) * 0.15
                + (trace.cost.completion_tokens / 1_000_000.0) * 0.60,
                6,
            )
        with self._lock:
            self._traces.insert(0, trace)
            self._traces = self._traces[: self._max_traces]
        return trace

    def list_traces(self, limit: int = 50) -> List[CopilotTraceMetric]:
        with self._lock:
            return self._traces[:limit]

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            total = len(self._traces)
            if not total:
                return {
                    "total_requests": 0, "total_tokens": 0, "total_estimated_cost_usd": 0.0,
                    "avg_total_time_ms": 0.0, "avg_confidence_score": None, "total_queries_generated": 0,
                }
            conf_vals = [t.investigation.confidence_score for t in self._traces if t.investigation.confidence_score is not None]
            return {
                "total_requests": total,
                "total_tokens": sum(t.cost.tokens_used for t in self._traces),
                "total_estimated_cost_usd": round(sum(t.cost.estimated_cost_usd for t in self._traces), 6),
                "avg_total_time_ms": round(sum(t.latency.total_time_ms for t in self._traces) / total, 2),
                "avg_confidence_score": round(sum(conf_vals) / len(conf_vals), 1) if conf_vals else None,
                "total_queries_generated": sum(t.investigation.number_of_queries_generated for t in self._traces),
            }
