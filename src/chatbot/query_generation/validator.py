"""
src/chatbot/query_generation/validator.py
Read-only SQL Safety Validator for Copilot-generated BigQuery queries.
Blocks DDL/DML/procedural execution, multi-statement injection, and INFORMATION_SCHEMA dumps,
while enforcing safe LIMIT bounds.
"""

import logging
import re
from typing import List, Optional, Set
from pydantic import BaseModel, Field

logger = logging.getLogger("card_risk.chatbot.query_generation.validator")

FORBIDDEN_KEYWORDS = [
    "INSERT",
    "UPDATE",
    "DELETE",
    "MERGE",
    "TRUNCATE",
    "CREATE",
    "ALTER",
    "DROP",
    "REPLACE",
    "EXECUTE IMMEDIATE",
    "EXECUTE",
    "CALL",
    "PROCEDURE",
    "FUNCTION",
    "GRANT",
    "REVOKE",
    "ASSERT",
    "EXPORT DATA",
    "LOAD DATA",
]

FORBIDDEN_PATTERNS = [
    re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE) for kw in FORBIDDEN_KEYWORDS
]

TABLE_EXTRACTION_PATTERN = re.compile(
    r"\b(?:FROM|JOIN)\s+`?([a-zA-Z0-9_\-\.]+)(?:`|\b)",
    re.IGNORECASE,
)

LIMIT_PATTERN = re.compile(r"\bLIMIT\s+(\d+)\b", re.IGNORECASE)


class SQLValidationResult(BaseModel):
    is_valid: bool
    sanitized_sql: str
    tables_accessed: List[str] = Field(default_factory=list)
    has_limit: bool = False
    injected_limit: Optional[int] = None
    violation_reasons: List[str] = Field(default_factory=list)
    is_readonly: bool = True


class SQLSafetyValidator:
    """Validates that a SQL query is strictly a single, read-only SELECT or WITH query."""

    def __init__(self, max_allowed_limit: int = 500, default_limit: int = 100):
        self.max_allowed_limit = max_allowed_limit
        self.default_limit = default_limit

    def strip_comments(self, sql: str) -> str:
        no_multiline = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        no_singleline = re.sub(r"(--|#).*?$", "", no_multiline, flags=re.MULTILINE)
        return no_singleline.strip()

    def extract_tables(self, sql: str) -> List[str]:
        matches = TABLE_EXTRACTION_PATTERN.findall(sql)
        tables: Set[str] = set()
        for match in matches:
            clean = match.strip("`'\" ").lower()
            if clean and clean not in {"unnest", "lateral", "select", "where", "group", "having"}:
                tables.add(clean)
        return sorted(tables)

    def validate(self, sql: str, request_limit: int = 100) -> SQLValidationResult:
        violations: List[str] = []

        if not sql or not sql.strip():
            return SQLValidationResult(
                is_valid=False,
                sanitized_sql="",
                violation_reasons=["SQL query cannot be empty."],
                is_readonly=False,
            )

        cleaned_sql = self.strip_comments(sql).strip()

        if ";" in cleaned_sql:
            parts = [p.strip() for p in cleaned_sql.split(";") if p.strip()]
            if len(parts) > 1:
                violations.append("Multiple statements separated by semicolon are forbidden.")
                return SQLValidationResult(
                    is_valid=False,
                    sanitized_sql="",
                    violation_reasons=violations,
                    is_readonly=False,
                )
            cleaned_sql = parts[0]

        first_token_match = re.match(r"^\s*([a-zA-Z]+)", cleaned_sql)
        if not first_token_match:
            return SQLValidationResult(
                is_valid=False,
                sanitized_sql="",
                violation_reasons=["Unable to determine statement starting token."],
                is_readonly=False,
            )

        first_token = first_token_match.group(1).upper()
        if first_token not in ("SELECT", "WITH"):
            violations.append(
                f"Statement must start with SELECT or WITH. Found '{first_token}' which is not permitted."
            )

        for pattern, kw in zip(FORBIDDEN_PATTERNS, FORBIDDEN_KEYWORDS):
            if kw == "REPLACE":
                if re.search(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?", cleaned_sql, re.IGNORECASE) or re.search(
                    r"\bREPLACE\s+(?:TABLE|VIEW|PROCEDURE)\b", cleaned_sql, re.IGNORECASE
                ):
                    violations.append("Forbidden DDL operation: CREATE OR REPLACE.")
                continue
            if pattern.search(cleaned_sql):
                violations.append(f"Forbidden keyword '{kw}' detected in query.")

        if re.search(r"\bINFORMATION_SCHEMA\b", cleaned_sql, re.IGNORECASE):
            violations.append("Direct INFORMATION_SCHEMA queries are blocked; use Schema Knowledge Repository.")

        tables = self.extract_tables(cleaned_sql)

        if violations:
            logger.warning(f"SQL validation failed: {violations}")
            return SQLValidationResult(
                is_valid=False,
                sanitized_sql="",
                tables_accessed=tables,
                violation_reasons=violations,
                is_readonly=False,
            )

        limit_match = LIMIT_PATTERN.search(cleaned_sql)
        has_limit = False
        injected_limit = None
        effective_limit = min(request_limit or self.default_limit, self.max_allowed_limit)

        if limit_match:
            has_limit = True
            current_limit = int(limit_match.group(1))
            if current_limit > self.max_allowed_limit:
                cleaned_sql = LIMIT_PATTERN.sub(f"LIMIT {self.max_allowed_limit}", cleaned_sql)
                injected_limit = self.max_allowed_limit
        else:
            cleaned_sql = f"{cleaned_sql}\nLIMIT {effective_limit}"
            injected_limit = effective_limit

        return SQLValidationResult(
            is_valid=True,
            sanitized_sql=cleaned_sql,
            tables_accessed=tables,
            has_limit=has_limit,
            injected_limit=injected_limit,
            violation_reasons=[],
            is_readonly=True,
        )
