"""
src/agents/schemas/dossier.py
Structured Investigation Dossier output contract conforming to Card_Risk_Requirement_Doc_2.pdf.
"""

from typing import List, Literal
from pydantic import BaseModel, Field
from .evidence import EvidenceItem


class InvestigationDossier(BaseModel):
    """
    The mandatory JSON output schema for every investigated alert.
    Conforms strictly to Requirement Doc 2 page 2 specifications.
    """
    alert_id: str = Field(
        description="The alert investigated (e.g. 'ALT-202609-001')"
    )
    evidence: List[EvidenceItem] = Field(
        default_factory=list,
        description="List of cited records. Every claimed fact must have an entry."
    )
    recommendation: Literal["CLEAR", "VERIFY", "ESCALATE"] = Field(
        description="The strict recommendation: ESCALATE (any red flag), CLEAR (legitimate verified reason), or VERIFY (unexplained anomaly)"
    )
    red_flags: List[str] = Field(
        default_factory=list,
        description="Warning signs and risk indicators found, each tied to cited evidence. If non-empty, recommendation cannot be CLEAR."
    )
    summary: str = Field(
        description="2 to 3 plain English sentences explaining what happened and why this recommendation was reached"
    )
    customer_questions: List[str] = Field(
        default_factory=list,
        description="Draft questions for the analyst to ask the cardholder. Populated ONLY when recommendation is VERIFY."
    )
    leads_followed: List[str] = Field(
        default_factory=list,
        description="Which of Leads A, B, C, D were followed and what each lead revealed"
    )
    confidence: Literal["LOW", "MEDIUM", "HIGH"] = Field(
        description="Confidence level of the recommendation"
    )
    confidence_reason: str = Field(
        description="A clear one-line justification for the assigned confidence rating"
    )
