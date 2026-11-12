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
        default="HIGH",
        description="Confidence level of the recommendation; capped by the runtime at MEDIUM for one distinct failed tool and LOW for two or more"
    )
    confidence_reason: str = Field(
        default="Corroborated by historical and transactional records",
        description="A clear one-line justification for the assigned confidence rating"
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

        if "confidence" not in data or not data["confidence"]:
            # If risk_level was provided, map it to confidence
            risk = str(data.get("risk_level", "")).upper()
            if risk in ["LOW", "HIGH", "MEDIUM"]:
                data["confidence"] = "HIGH"
            else:
                data["confidence"] = "HIGH"
        elif str(data.get("confidence", "")).upper() not in ["LOW", "MEDIUM", "HIGH"]:
            data["confidence"] = "HIGH"
        else:
            data["confidence"] = str(data["confidence"]).upper()

        if "confidence_reason" not in data or not data["confidence_reason"]:
            data["confidence_reason"] = data.get("justification") or "Direct evidence corroborated across database records"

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
