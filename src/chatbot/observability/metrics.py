"""
src/chatbot/observability/metrics.py
Observability & Monitoring tracker for Copilot interactions and autonomous investigations.
Tracks Cost Metrics, Latency Metrics, and Investigation Metrics.
"""

import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4
from pydantic import BaseModel, Field

# Approximate Gemini 2.5 Flash pricing per 1M tokens (USD)
PROMPT_COST_PER_1M_USD = 0.15
COMPLETION_COST_PER_1M_USD = 0.60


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


def estimate_llm_cost(prompt_tokens: int, completion_tokens: int) -> float:
    cost = (prompt_tokens / 1_000_000.0) * PROMPT_COST_PER_1M_USD + (
        completion_tokens / 1_000_000.0
    ) * COMPLETION_COST_PER_1M_USD
    return round(cost, 6)


class ObservabilityTracker:
    """In-memory telemetry store providing aggregated dashboard summaries and recent traces."""

    def __init__(self, max_traces: int = 500):
        self._lock = threading.Lock()
        self._traces: List[CopilotTraceMetric] = []
        self._max_traces = max_traces

    def record_trace(self, trace: CopilotTraceMetric) -> CopilotTraceMetric:
        if trace.cost.estimated_cost_usd == 0.0 and (trace.cost.prompt_tokens or trace.cost.completion_tokens):
            trace.cost.estimated_cost_usd = estimate_llm_cost(
                trace.cost.prompt_tokens, trace.cost.completion_tokens
            )
        with self._lock:
            self._traces.insert(0, trace)
            if len(self._traces) > self._max_traces:
                self._traces = self._traces[: self._max_traces]
        return trace

    def list_traces(self, limit: int = 50) -> List[CopilotTraceMetric]:
        with self._lock:
            return self._traces[:limit]

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            total = len(self._traces)
            if total == 0:
                return {
                    "total_requests": 0,
                    "total_tokens": 0,
                    "total_estimated_cost_usd": 0.0,
                    "avg_total_time_ms": 0.0,
                    "avg_planning_time_ms": 0.0,
                    "avg_query_execution_time_ms": 0.0,
                    "avg_confidence_score": None,
                    "total_queries_generated": 0,
                }
            total_tokens = sum(t.cost.tokens_used for t in self._traces)
            total_cost = round(sum(t.cost.estimated_cost_usd for t in self._traces), 6)
            avg_total = round(sum(t.latency.total_time_ms for t in self._traces) / total, 2)
            avg_plan = round(sum(t.latency.planning_time_ms for t in self._traces) / total, 2)
            avg_q = round(sum(t.latency.query_execution_time_ms for t in self._traces) / total, 2)
            conf_vals = [
                t.investigation.confidence_score
                for t in self._traces
                if t.investigation.confidence_score is not None
            ]
            avg_conf = round(sum(conf_vals) / len(conf_vals), 1) if conf_vals else None
            total_queries = sum(t.investigation.number_of_queries_generated for t in self._traces)
            return {
                "total_requests": total,
                "total_tokens": total_tokens,
                "total_estimated_cost_usd": total_cost,
                "avg_total_time_ms": avg_total,
                "avg_planning_time_ms": avg_plan,
                "avg_query_execution_time_ms": avg_q,
                "avg_confidence_score": avg_conf,
                "total_queries_generated": total_queries,
            }
