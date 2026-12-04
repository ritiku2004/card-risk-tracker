"""
src/chatbot/investigations/models.py
Structured contracts for autonomous multi-step investigations and findings.
"""

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field

from src.chatbot.reasoning import InvestigationConfidence


class Hypothesis(BaseModel):
    id: str
    name: str
    description: str
    required_evidence: List[str] = Field(default_factory=list)
    indicators: List[str] = Field(default_factory=list)
    status: Literal["SUPPORTED", "DISPROVEN", "INCONCLUSIVE"] = "INCONCLUSIVE"


class EvidenceQueryStep(BaseModel):
    evidence_target: str
    hypothesis_id: str
    sql: str
    status: str
    rows_returned: int = 0
    tables_accessed: List[str] = Field(default_factory=list)
    execution_time_ms: float = 0.0
    sample_rows: List[Dict[str, Any]] = Field(default_factory=list)
    error: Optional[str] = None


class InvestigationFindings(BaseModel):
    investigation_id: str
    alert_id: Optional[str] = None
    customer_id: Optional[str] = None
    rule_id: Optional[str] = None
    executive_summary: str
    supporting_evidence: List[str] = Field(default_factory=list)
    risk_indicators: List[str] = Field(default_factory=list)
    contradictory_evidence: List[str] = Field(default_factory=list)
    final_recommendation: Literal["ESCALATE", "VERIFY", "CLEAR"]
    confidence_level: InvestigationConfidence
    hypotheses_evaluated: List[Hypothesis] = Field(default_factory=list)
    queries_executed: List[EvidenceQueryStep] = Field(default_factory=list)
    reasoning_steps: List[str] = Field(default_factory=list)
    sar_notes: Optional[str] = None
