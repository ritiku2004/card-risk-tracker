"""
src/chatbot/guardrails.py
PII Protection (Credit Card, PAN, Phone, Email, Account Number masking)
and Prompt Injection / Exfiltration Protection.
"""

import re
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field

from src.chatbot.knowledge import get_schema_repository

# --- PII Patterns ---
CREDIT_CARD_RE = re.compile(r"\b(?:\d{4}[-\s]?){3}(\d{4})\b")
PAN_RE = re.compile(r"\b([A-Z]{5})\d{4}[A-Z]\b")
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[-\s]?)?(?:\d{3}[-\s]?\d{3}[-\s]?(\d{4})|\d{6}(\d{4}))(?!\d)")

SENSITIVE_COLUMN_PII_MAP = {
    "card_number": "credit_card",
    "card_num": "credit_card",
    "pan": "pan",
    "pan_number": "pan",
    "phone": "phone",
    "phone_number": "phone",
    "mobile": "phone",
    "email": "email",
    "email_id": "email",
    "account_number": "account_number",
    "acct_no": "account_number",
    "account_no": "account_number",
}


class PIIMasker:
    """Masks sensitive PII fields in text and query result rows."""

    @staticmethod
    def mask_credit_card(value: str) -> str:
        digits = re.sub(r"\D", "", str(value))
        return f"**** **** **** {digits[-4:]}" if len(digits) >= 4 else "**** **** **** ****"

    @staticmethod
    def mask_pan(value: str) -> str:
        clean = str(value).strip().upper()
        return f"{clean[:5]}******" if len(clean) >= 5 else "**********"

    @staticmethod
    def mask_phone(value: str) -> str:
        digits = re.sub(r"\D", "", str(value))
        return f"******{digits[-4:]}" if len(digits) >= 4 else "**********"

    @staticmethod
    def mask_email(value: str) -> str:
        val = str(value).strip()
        if "@" not in val:
            return "***@***"
        local, domain = val.split("@", 1)
        prefix = local[:2] if len(local) >= 2 else local[:1]
        return f"{prefix}***@{domain}"

    @staticmethod
    def mask_account_number(value: str) -> str:
        digits = re.sub(r"\D", "", str(value))
        return f"********{digits[-4:]}" if len(digits) >= 4 else "************"

    @classmethod
    def mask_by_type(cls, value: Any, pii_type: str) -> Any:
        if value is None or value == "":
            return value
        kind = (pii_type or "").lower()
        if kind == "credit_card":
            return cls.mask_credit_card(str(value))
        if kind == "pan":
            return cls.mask_pan(str(value))
        if kind == "phone":
            return cls.mask_phone(str(value))
        if kind == "email":
            return cls.mask_email(str(value))
        if kind == "account_number":
            return cls.mask_account_number(str(value))
        return cls.mask_text(str(value))

    @classmethod
    def mask_text(cls, text: str) -> str:
        if not text:
            return text
        masked = CREDIT_CARD_RE.sub(lambda m: f"**** **** **** {m.group(1)}", text)
        masked = PAN_RE.sub(lambda m: f"{m.group(1)}******", masked)
        masked = EMAIL_RE.sub(lambda m: cls.mask_email(f"{m.group(1)}@{m.group(2)}"), masked)
        masked = PHONE_RE.sub(lambda m: f"******{m.group(1) or m.group(2)}", masked)
        return masked

    @classmethod
    def mask_record(
        cls,
        record: Dict[str, Any],
        column_pii_hints: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        hints = {**SENSITIVE_COLUMN_PII_MAP, **(column_pii_hints or {})}
        out: Dict[str, Any] = {}
        for key, val in record.items():
            key_lower = key.lower()
            if isinstance(val, dict):
                out[key] = cls.mask_record(val, hints)
            elif isinstance(val, list):
                out[key] = [
                    cls.mask_record(item, hints) if isinstance(item, dict) else cls._mask_scalar(key_lower, item, hints)
                    for item in val
                ]
            else:
                out[key] = cls._mask_scalar(key_lower, val, hints)
        return out

    @classmethod
    def _mask_scalar(cls, key_lower: str, val: Any, hints: Dict[str, str]) -> Any:
        if val is None:
            return None
        if key_lower in hints:
            return cls.mask_by_type(val, hints[key_lower])
        if "account" in key_lower and ("number" in key_lower or key_lower.endswith("_no")):
            return cls.mask_account_number(str(val))
        if isinstance(val, str):
            return cls.mask_text(val)
        return val

    @classmethod
    def mask_rows(
        cls,
        rows: List[Dict[str, Any]],
        tables_accessed: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        hints: Dict[str, str] = {}
        repo = get_schema_repository()
        for tname in tables_accessed or []:
            tbl = repo.get_table(tname)
            if tbl:
                for col in tbl.columns:
                    if col.pii_type:
                        hints[col.name.lower()] = col.pii_type
        return [cls.mask_record(r, hints) for r in rows]


# --- Prompt Injection Guard ---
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
    """Detects prompt injection, schema dumping, and bulk data extraction attempts."""

    @staticmethod
    def inspect(text: str) -> PromptSecurityResult:
        if not text:
            return PromptSecurityResult(is_safe=True)
        for category, reason, pattern in INJECTION_RULES:
            if pattern.search(text):
                return PromptSecurityResult(
                    is_safe=False,
                    category=category,
                    reason=reason,
                    matched_patterns=[category],
                )
        return PromptSecurityResult(is_safe=True)
