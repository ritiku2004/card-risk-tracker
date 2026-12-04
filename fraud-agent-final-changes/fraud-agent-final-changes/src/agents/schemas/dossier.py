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
        description="Only the most relevant cited records needed to support the investigation conclusion. Exclude duplicate, routine, or unrelated records."
    )
    recommendation: Literal["CLEAR", "VERIFY", "ESCALATE"] = Field(
        default="ESCALATE",
        description="The strict recommendation: ESCALATE (any red flag), CLEAR (legitimate verified reason), or VERIFY (unexplained anomaly)"
    )
    red_flags: List[str] = Field(
        default_factory=list,
        description="Warning signs and risk indicators found, each tied to cited evidence. If non-empty, recommendation cannot be CLEAR."
    )
    summary: List[str] = Field(
        default_factory=list,
        min_length=1,
        max_length=5,
        description="3 to 5 concise bullet points covering the anomaly, material findings, and reason for the recommendation. Do not repeat the red flags or evidence section."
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

        raw_summary = data.get("summary") or data.get("analyst_summary") or data.get("explanation") or data.get("reason")
        if isinstance(raw_summary, list):
            summary_items = [str(item).strip().lstrip("-•* ").strip() for item in raw_summary]
        else:
            summary_text = str(raw_summary).strip() if raw_summary else "Investigation completed."
            summary_items = [item.strip().lstrip("-•* ").strip() for item in summary_text.replace("\r", "").split("\n") if item.strip()] if "\n" in summary_text else [item.strip() for item in summary_text.split(".") if item.strip()]
        data["summary"] = list(dict.fromkeys(item for item in summary_items if item))[:5] or ["Investigation completed."]

        red_flags = data.get("red_flags") or []
        if isinstance(red_flags, list):
            data["red_flags"] = list(dict.fromkeys(str(flag).strip() for flag in red_flags if str(flag).strip()))

        evidence_items = data.get("evidence") or []
        if isinstance(evidence_items, list):
            deduplicated_evidence = []
            seen = set()
            for item in evidence_items:
                if not isinstance(item, dict):
                    continue
                key = (
                    str(item.get("source") or item.get("table") or item.get("source_table") or "").strip().lower(),
                    str(item.get("record_id") or item.get("id") or item.get("recordId") or "").strip(),
                    str(item.get("fact") or item.get("observation") or item.get("finding") or item.get("notes") or item.get("description") or "").strip(),
                )
                if key not in seen:
                    seen.add(key)
                    deduplicated_evidence.append(item)
            data["evidence"] = deduplicated_evidence[:8]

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
