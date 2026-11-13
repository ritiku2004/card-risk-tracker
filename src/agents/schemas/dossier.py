"""
src/agents/schemas/dossier.py
Structured Investigation Dossier output contract conforming to Card_Risk_Requirement_Doc_2.pdf.
"""

from typing import List, Literal, Optional
from pydantic import BaseModel, Field, model_validator
from .evidence import EvidenceItem


class InvestigationDossier(BaseModel):
    """
    The mandatory JSON output schema for every investigated alert.
    Conforms strictly to Requirement Doc 2 page 2 specifications.
    Includes smart aliases and fallback normalization so LLM field variations
    never cause validation failures.
    """
    alert_id: str = Field(
        description="The alert investigated (e.g. 'ALT-202609-001')"
    )
    evidence: List[EvidenceItem] = Field(
        default_factory=list,
        description="List of cited records. Every claimed fact must have an entry."
    )
    recommendation: Literal["CLEAR", "VERIFY", "ESCALATE"] = Field(
        default="ESCALATE",
        description="The strict recommendation: ESCALATE (any red flag), CLEAR (legitimate verified reason), or VERIFY (unexplained anomaly)"
    )
    red_flags: List[str] = Field(
        default_factory=list,
        description="Warning signs and risk indicators found, each tied to cited evidence. If non-empty, recommendation cannot be CLEAR."
    )
    summary: str = Field(
        default="",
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
        default="LOW",
        description="Agent's confidence in the evidence supporting its recommendation, not the risk level; subject to runtime safeguards"
    )
    confidence_reason: str = Field(
        default="No confidence rationale was provided by the agent.",
        description="Explain the evidence supporting the confidence rating and any investigation limitations"
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: dict):
        if not isinstance(data, dict):
            return data

        # Map common LLM naming variations to strict Doc 2 contract
        if "alert_id" not in data or not data["alert_id"]:
            data["alert_id"] = data.get("investigation_id") or "UNKNOWN_ALERT"

        if "summary" not in data or not data["summary"]:
            data["summary"] = data.get("analyst_summary") or data.get("explanation") or data.get("reason") or "Investigation completed."

        confidence = str(data.get("confidence") or "").strip().upper()
        reason = data.get("confidence_reason") or data.get("justification")
        if confidence not in ["LOW", "MEDIUM", "HIGH"]:
            data["confidence"] = "LOW"
            fallback_reason = (
                "Confidence was not provided by the agent."
                if not confidence else "The agent provided an invalid confidence rating."
            )
            data["confidence_reason"] = f"{fallback_reason} {reason}" if reason else fallback_reason
        else:
            data["confidence"] = confidence
            data["confidence_reason"] = reason or "No confidence rationale was provided by the agent."

        if "recommendation" in data:
            rec = str(data["recommendation"]).upper().strip()
            if "CLEAR" in rec:
                data["recommendation"] = "CLEAR"
            elif "VERIFY" in rec:
                data["recommendation"] = "VERIFY"
            else:
                data["recommendation"] = "ESCALATE"
        elif "action" in data:
            act = str(data["action"]).upper().strip()
            if "CLEAR" in act:
                data["recommendation"] = "CLEAR"
            elif "VERIFY" in act:
                data["recommendation"] = "VERIFY"
            else:
                data["recommendation"] = "ESCALATE"


        return data
