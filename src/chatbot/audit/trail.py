"""
src/chatbot/audit/trail.py
Investigation Audit Trail store capturing full explainability & compliance records:
User Question, Generated Plan, Generated Queries, Data Retrieved, Reasoning Steps,
Findings, and Final Response.
"""

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4
from pydantic import BaseModel, Field

from src.chatbot.guardrails import GuardrailsManager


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
    user_id: str = "anonymous_analyst"
    user_role: str = "analyst"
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
    """Thread-safe Investigation Audit Trail store with optional JSONL persistence."""

    def __init__(self, persist_path: Optional[Path] = None, max_records: int = 500):
        self._lock = threading.Lock()
        self._records: List[InvestigationAuditRecord] = []
        self._persist_path = persist_path
        self._max_records = max_records
        self.guardrails = GuardrailsManager()

    def record(self, entry: InvestigationAuditRecord) -> InvestigationAuditRecord:
        # Ensure PII is masked in audit logs before storage
        masked_data = self.guardrails.mask_rows(entry.data_retrieved[:20])
        sanitized = entry.model_copy(
            update={
                "user_question": self.guardrails.mask_text(entry.user_question),
                "data_retrieved": masked_data,
                "final_response": self.guardrails.mask_text(entry.final_response),
            }
        )
        with self._lock:
            self._records.insert(0, sanitized)
            if len(self._records) > self._max_records:
                self._records = self._records[: self._max_records]
            if self._persist_path:
                try:
                    self._persist_path.parent.mkdir(parents=True, exist_ok=True)
                    with open(self._persist_path, "a", encoding="utf-8") as f:
                        f.write(sanitized.model_dump_json() + "\n")
                except Exception:
                    pass
        return sanitized

    def list_records(
        self,
        limit: int = 50,
        alert_id: Optional[str] = None,
        customer_id: Optional[str] = None,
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
            for r in self._records:
                if r.audit_id == audit_id:
                    return r
        return None
