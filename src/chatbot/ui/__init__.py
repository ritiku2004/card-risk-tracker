"""Copilot UI configuration & context helpers."""

COPILOT_PAGE_SUGGESTIONS = {
    "standalone": [
        "Show the top 10 customers by revenue this month",
        "Generate weekly fraud report",
        "Generate executive fraud report",
        "Explain Card Testing fraud pattern",
        "Give me all details of customer CUST_0001",
    ],
    "alert_details": [
        "Investigate this alert",
        "What is suspicious here?",
        "Summarize this case",
        "Generate SAR notes",
        "Generate customer fraud report",
    ],
    "investigation": [
        "Investigate this alert",
        "What is suspicious here?",
        "Generate SAR notes",
    ],
    "customer_profile": [
        "Generate customer fraud report",
        "Show recent transactions and security events for this customer",
        "What alerts has this customer triggered?",
    ],
}

__all__ = ["COPILOT_PAGE_SUGGESTIONS"]
