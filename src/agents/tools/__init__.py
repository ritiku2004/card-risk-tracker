"""
src/agents/tools/__init__.py
Central registry of all 8 Read-Only BigQuery Tools for Card Risk Investigation Agent.
"""

from .alert_tools import get_alert, get_customer, get_transactions
from .lead_tools import (
    get_merchant,
    get_account_events,
    get_common_point,
    get_repayments,
)
from .notes_tools import get_notes

# Complete list of tool functions exposed to Gemini 2.5 Flash
ALL_TOOLS = [
    get_alert,
    get_customer,
    get_transactions,
    get_merchant,
    get_account_events,
    get_common_point,
    get_repayments,
    get_notes,
]

__all__ = [
    "ALL_TOOLS",
    "get_alert",
    "get_customer",
    "get_transactions",
    "get_merchant",
    "get_account_events",
    "get_common_point",
    "get_repayments",
    "get_notes",
]
