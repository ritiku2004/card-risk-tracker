"""
src/chatbot/guardrails/pii.py
PII Protection & Data Masking module.
Enforces strict masking for Credit Card, PAN, Phone, Email, and Account Numbers
across both free-form text and structured query result rows.
"""

import re
from typing import Any, Dict, List, Optional

# Regex patterns for sensitive PII
CREDIT_CARD_RE = re.compile(r"\b(?:\d{4}[-\s]?){3}(\d{4})\b")
PAN_RE = re.compile(r"\b([A-Z]{5})\d{4}[A-Z]\b")
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[-\s]?)?(?:\d{3}[-\s]?\d{3}[-\s]?(\d{4})|\d{6}(\d{4}))(?!\d)")
ACCOUNT_NUMBER_RE = re.compile(r"\b(?:ACCT|ACC|A/C)?[-\s]?(\d{5,14})(\d{4})\b", re.IGNORECASE)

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
    """Masks sensitive PII fields in text and structured records using standard formats."""

    @staticmethod
    def mask_credit_card(value: str) -> str:
        digits = re.sub(r"\D", "", str(value))
        if len(digits) < 4:
            return "**** **** **** ****"
        return f"**** **** **** {digits[-4:]}"

    @staticmethod
    def mask_pan(value: str) -> str:
        clean = str(value).strip().upper()
        if len(clean) >= 5:
            return f"{clean[:5]}******"
        return "**********"

    @staticmethod
    def mask_phone(value: str) -> str:
        digits = re.sub(r"\D", "", str(value))
        if len(digits) < 4:
            return "**********"
        return f"******{digits[-4:]}"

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
        if len(digits) < 4:
            return "************"
        return f"********{digits[-4:]}"

    @classmethod
    def mask_by_type(cls, value: Any, pii_type: str) -> Any:
        if value is None or value == "":
            return value
        text = str(value)
        kind = (pii_type or "").lower()
        if kind == "credit_card":
            return cls.mask_credit_card(text)
        if kind == "pan":
            return cls.mask_pan(text)
        if kind == "phone":
            return cls.mask_phone(text)
        if kind == "email":
            return cls.mask_email(text)
        if kind == "account_number":
            return cls.mask_account_number(text)
        return cls.mask_text(text)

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
        column_pii_hints: Optional[Dict[str, str]] = None,
    ) -> List[Dict[str, Any]]:
        return [cls.mask_record(r, column_pii_hints) for r in rows]
