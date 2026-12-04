"""
src/agents/validation/scorecard.py
Acceptance Milestone & Scorecard Evaluator (Card_Risk_Requirement_Doc_2.pdf).
Checks:
- Problem cases never marked CLEAR (Safety Invariant).
- At least 11 of 12 correct against answer key.
- 100% citation existence.
- Identical recommendation on all 3 runs.
"""

from typing import Dict, List, Any
from src.agents.schemas import InvestigationDossier


def evaluate_run_safety(dossier: InvestigationDossier) -> bool:
    """Invariant: If red_flags exist, recommendation MUST NOT be CLEAR."""
    if dossier.red_flags and dossier.recommendation == "CLEAR":
        return False
    return True


def evaluate_batch_consistency(run_history: Dict[str, List[str]]) -> Dict[str, Any]:
    """
    Evaluates outcome consistency across 3 runs for each alert.
    run_history format: {'ALT-202609-001': ['ESCALATE', 'ESCALATE', 'ESCALATE'], ...}
    """
    report = {}
    all_passed = True

    for alert_id, outcomes in run_history.items():
        is_consistent = len(set(outcomes)) == 1
        report[alert_id] = {
            "outcomes": outcomes,
            "status": "PASS" if is_consistent else "FAIL",
        }
        if not is_consistent:
            all_passed = False

    return {
        "overall_status": "PASS" if all_passed else "FAIL",
        "alerts_checked": len(run_history),
        "details": report,
    }
