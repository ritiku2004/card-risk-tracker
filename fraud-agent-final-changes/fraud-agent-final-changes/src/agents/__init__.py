"""
src/agents/__init__.py
Clean, modular entry-point for Card Risk Investigation Agent.
Follows Google ADK standards and Card_Risk_Requirement_Doc_2.pdf.
"""

from .investigator import ADKRiskInvestigationAgent
from .schemas import InvestigationDossier, EvidenceItem
from .tools import ALL_TOOLS
from .orchestration import run_batch_investigations
from .validation import CitationVerifier, evaluate_run_safety, evaluate_batch_consistency

# Backward-compatibility alias
RiskInvestigationAgent = ADKRiskInvestigationAgent

__all__ = [
    "ADKRiskInvestigationAgent",
    "RiskInvestigationAgent",
    "InvestigationDossier",
    "EvidenceItem",
    "ALL_TOOLS",
    "run_batch_investigations",
    "CitationVerifier",
    "evaluate_run_safety",
    "evaluate_batch_consistency",
]
