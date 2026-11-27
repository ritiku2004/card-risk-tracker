import pytest

from src.agents.investigator.investigator_agent import ADKRiskInvestigationAgent


@pytest.fixture
def agent():
    return ADKRiskInvestigationAgent.__new__(ADKRiskInvestigationAgent)


def test_strict_parser_rejects_unterminated_json(agent):
    text = '{"alert_id":"ALT-202609-003","evidence":[{"fact":"truncated'

    with pytest.raises(ValueError):
        agent._parse_json_response(text, "ALT-202609-003", strict=True)


def test_strict_parser_accepts_valid_dossier(agent):
    text = """
    {
      "alert_id": "ALT-202609-003",
      "evidence": [],
      "recommendation": "VERIFY",
      "red_flags": [],
      "summary": "No verified evidence explained the anomaly.",
      "customer_questions": ["Please explain the disputed transactions."],
      "leads_followed": ["Lead A"],
      "confidence": "LOW",
      "confidence_reason": "Evidence is incomplete."
    }
    """

    dossier = agent._parse_json_response(text, "ALT-202609-003", strict=True)

    assert dossier.alert_id == "ALT-202609-003"
    assert dossier.recommendation == "VERIFY"


def test_strict_parser_rejects_alert_id_mismatch(agent):
    text = '{"alert_id":"ALT-202609-999","recommendation":"VERIFY","evidence":[],"red_flags":[]}'

    with pytest.raises(ValueError, match="does not match"):
        agent._parse_json_response(text, "ALT-202609-003", strict=True)


def test_strict_parser_rejects_clear_with_red_flags(agent):
    text = '{"alert_id":"ALT-202609-003","recommendation":"CLEAR","evidence":[],"red_flags":["Suspicious activity"]}'

    with pytest.raises(ValueError, match="conflicts"):
        agent._parse_json_response(text, "ALT-202609-003", strict=True)
