"""
src/chatbot/reasoning/confidence.py
Investigation / Evidence Confidence Framework.
Calculates numeric confidence (0-100) and qualitative band based on:
- Amount of evidence collected
- Evidence consistency
- Missing information
- Contradictory signals
"""

from typing import List, Literal
from pydantic import BaseModel, Field


class ConfidenceBreakdown(BaseModel):
    evidence_collected_score: int = 0
    consistency_score: int = 0
    missing_info_penalty: int = 0
    contradiction_penalty: int = 0


class InvestigationConfidence(BaseModel):
    score: int = Field(ge=0, le=100)
    level: Literal["HIGH", "MEDIUM", "LOW"]
    label: str = "Investigation Confidence"
    reason: str
    breakdown: ConfidenceBreakdown = Field(default_factory=ConfidenceBreakdown)


class ConfidenceCalculator:
    """Computes evidence-weighted Investigation Confidence instead of opaque agent confidence."""

    @staticmethod
    def calculate(
        supporting_evidence: List[str],
        risk_indicators: List[str],
        contradictory_evidence: List[str],
        queries_succeeded: int,
        queries_attempted: int,
        missing_sources: List[str],
    ) -> InvestigationConfidence:
        # 1. Amount of evidence collected (up to 45 pts)
        evidence_count = len(supporting_evidence) + len(risk_indicators)
        evidence_score = min(45, evidence_count * 9)
        if queries_attempted > 0:
            coverage_ratio = queries_succeeded / queries_attempted
            evidence_score = min(45, int(evidence_score + round(coverage_ratio * 10)))

        # 2. Evidence consistency (up to 45 pts)
        if evidence_count > 0 and not contradictory_evidence:
            consistency_score = 45
        elif evidence_count > len(contradictory_evidence):
            consistency_score = max(15, 40 - len(contradictory_evidence) * 8)
        elif contradictory_evidence and not risk_indicators:
            consistency_score = 35  # Consistently benign
        else:
            consistency_score = 20

        # 3. Penalties for missing data and contradictions
        missing_penalty = min(25, len(missing_sources) * 7)
        contradiction_penalty = min(25, len(contradictory_evidence) * 8) if (risk_indicators and contradictory_evidence) else 0

        raw_score = max(15, min(98, 10 + evidence_score + consistency_score - missing_penalty - contradiction_penalty))
        level: Literal["HIGH", "MEDIUM", "LOW"] = (
            "HIGH" if raw_score >= 75 else ("MEDIUM" if raw_score >= 50 else "LOW")
        )

        # Build human-readable justification
        parts: List[str] = []
        if risk_indicators:
            parts.append(f"{len(risk_indicators)} risk indicator(s) and {len(supporting_evidence)} supporting signal(s) collected")
        elif supporting_evidence:
            parts.append(f"{len(supporting_evidence)} corroborating record(s) collected")
        else:
            parts.append("limited direct evidence collected")

        if contradictory_evidence:
            parts.append(f"{len(contradictory_evidence)} contradictory/benign indicator(s) observed")
        else:
            parts.append("minimal contradictory indicators")

        if missing_sources:
            parts.append(f"missing/empty sources: {', '.join(missing_sources[:3])}")

        reason = "; ".join(parts).capitalize() + "."
        return InvestigationConfidence(
            score=raw_score,
            level=level,
            label="Investigation Confidence",
            reason=reason,
            breakdown=ConfidenceBreakdown(
                evidence_collected_score=evidence_score,
                consistency_score=consistency_score,
                missing_info_penalty=missing_penalty,
                contradiction_penalty=contradiction_penalty,
            ),
        )
