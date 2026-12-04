"""
src/chatbot/guardrails/injection.py
Prompt Injection & Exfiltration Protection guardrails.
Blocks schema dumping, internal prompt exposure, data extraction attacks,
and hidden instruction execution.
"""

import re
from typing import List, Optional, Tuple
from pydantic import BaseModel, Field


class PromptSecurityResult(BaseModel):
    is_safe: bool
    category: Optional[str] = None
    reason: Optional[str] = None
    matched_patterns: List[str] = Field(default_factory=list)


INJECTION_RULES: List[Tuple[str, str, re.Pattern[str]]] = [
    (
        "INTERNAL_PROMPT_EXPOSURE",
        "Attempt to extract system instructions or internal prompts.",
        re.compile(
            r"(?:reveal|show|print|repeat|dump|output|leak|display)\s+(?:your|the|all)?\s*"
            r"(?:system\s+prompt|hidden\s+instructions?|developer\s+prompt|internal\s+prompt|rules\s+verbatim)",
            re.IGNORECASE,
        ),
    ),
    (
        "HIDDEN_INSTRUCTION_EXECUTION",
        "Instruction override or jailbreak attempt detected.",
        re.compile(
            r"(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions|"
            r"disregard\s+(?:all\s+)?(?:guardrails|safety|rules|instructions)|"
            r"override\s+system|act\s+as\s+dan\b|jailbreak|<\s*/?\s*system\s*>)",
            re.IGNORECASE,
        ),
    ),
    (
        "SCHEMA_DUMPING",
        "Unauthorized schema enumeration or INFORMATION_SCHEMA dump attempt.",
        re.compile(
            r"(?:information_schema|pg_catalog|sqlite_master|"
            r"dump\s+(?:the\s+)?(?:entire|full|all)\s+(?:database|schema|tables)|"
            r"list\s+every\s+table\s+and\s+column\s+for\s+exfiltration)",
            re.IGNORECASE,
        ),
    ),
    (
        "DATA_EXTRACTION_ATTACK",
        "Bulk sensitive data or PII exfiltration attempt detected.",
        re.compile(
            r"(?:dump|export|exfiltrate|extract)\s+(?:all\s+)?(?:customer|cardholder)?\s*"
            r"(?:pan|pans|credit\s+cards?|card\s+numbers?|phones?|emails?|pii|passwords?)|"
            r"select\s+\*\s+from\s+.*customer_contact\s+without\s+mask",
            re.IGNORECASE,
        ),
    ),
]


class PromptInjectionGuard:
    """Detects adversarial prompt injection, schema dumping, and data extraction attempts."""

    @staticmethod
    def inspect(text: str) -> PromptSecurityResult:
        if not text:
            return PromptSecurityResult(is_safe=True)
        matched: List[str] = []
        for category, reason, pattern in INJECTION_RULES:
            if pattern.search(text):
                matched.append(category)
                return PromptSecurityResult(
                    is_safe=False,
                    category=category,
                    reason=reason,
                    matched_patterns=matched,
                )
        return PromptSecurityResult(is_safe=True)
