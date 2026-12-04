"""
src/analytics/validator.py
SQL Safety Validator for AI-generated BigQuery queries.
Ensures strict read-only compliance, blocks DDL/DML/administrative commands,
enforces single-statement constraints, and injects safe query LIMITs.
"""

import re
import logging
from typing import List, Tuple, Set
from src.analytics.models import SQLValidationResult

logger = logging.getLogger("card_risk.analytics.validator")

# Forbidden operational keywords (case-insensitive) that modify data, schemas, or execute scripts
FORBIDDEN_KEYWORDS = [
    # DML
    "INSERT",
    "UPDATE",
    "DELETE",
    "MERGE",
    "TRUNCATE",
    # DDL
    "CREATE",
    "ALTER",
    "DROP",
    "REPLACE",
    # Administrative & Procedural
    "EXECUTE IMMEDIATE",
    "EXECUTE",
    "CALL",
    "PROCEDURE",
    "FUNCTION",
    "GRANT",
    "REVOKE",
    "ASSERT",
    # Data export / loading
    "EXPORT DATA",
    "LOAD DATA",
]

# Regex patterns for forbidden tokens using word boundaries
FORBIDDEN_PATTERNS = [
    re.compile(rf"\b{re.escape(kw)}\b", re.IGNORECASE) for kw in FORBIDDEN_KEYWORDS
]

# Patterns for identifying tables in SELECT and JOIN clauses
TABLE_EXTRACTION_PATTERN = re.compile(
    r"\b(?:FROM|JOIN)\s+`?([a-zA-Z0-9_\-\.]+)(?:`|\b)",
    re.IGNORECASE,
)

LIMIT_PATTERN = re.compile(r"\bLIMIT\s+(\d+)\b", re.IGNORECASE)


class SQLSafetyValidator:
    """
    Validates that a SQL string is strictly a single, read-only SELECT or WITH statement.
    Rejects any statement attempting DDL, DML, execution, or multi-statement injection.
    """

    def __init__(self, max_allowed_limit: int = 500, default_limit: int = 100):
        self.max_allowed_limit = max_allowed_limit
        self.default_limit = default_limit

    def strip_comments(self, sql: str) -> str:
        """Removes single-line (-- or #) and multi-line (/* ... */) comments."""
        # Remove multi-line comments
        no_multiline = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
        # Remove single-line comments (-- and #)
        no_singleline = re.sub(r"(--|#).*?$", "", no_multiline, flags=re.MULTILINE)
        return no_singleline.strip()

    def extract_tables(self, sql: str) -> List[str]:
        """Extracts referenced table names from FROM and JOIN clauses."""
        matches = TABLE_EXTRACTION_PATTERN.findall(sql)
        tables: Set[str] = set()
        for match in matches:
            clean = match.strip("`'\" ").lower()
            # Exclude subqueries, CTE aliases or generic keywords if matched
            if clean and clean not in {"unnest", "lateral", "select", "where", "group", "having"}:
                tables.add(clean)
        return sorted(list(tables))

    def validate(self, sql: str, request_limit: int = 100) -> SQLValidationResult:
        """
        Validates the given SQL string.
        Returns a SQLValidationResult indicating validity, violation reasons,
        extracted tables, and a sanitized query with enforced LIMIT.
        """
        violations: List[str] = []

        if not sql or not sql.strip():
            return SQLValidationResult(
                is_valid=False,
                sanitized_sql="",
                violation_reasons=["SQL query cannot be empty."],
                is_readonly=False,
            )

        # 1. Strip comments to inspect real executed tokens
        cleaned_sql = self.strip_comments(sql).strip()

        # 2. Check for multiple statements via semicolons
        # Trailing semicolon is allowed; internal semicolons indicate multi-statement injection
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

        # 3. Ensure the statement starts strictly with SELECT or WITH
        first_token_match = re.match(r"^\s*([a-zA-Z]+)", cleaned_sql)
        if not first_token_match:
            violations.append("Unable to determine statement starting token.")
            return SQLValidationResult(
                is_valid=False,
                sanitized_sql="",
                violation_reasons=violations,
                is_readonly=False,
            )

        first_token = first_token_match.group(1).upper()
        if first_token not in ("SELECT", "WITH"):
            violations.append(
                f"Statement must start with SELECT or WITH. Found '{first_token}' which is not permitted."
            )

        # 4. Check for forbidden keywords anywhere in the cleaned query
        for pattern, kw in zip(FORBIDDEN_PATTERNS, FORBIDDEN_KEYWORDS):
            # Special check: 'REPLACE' could appear inside string functions like REGEXP_REPLACE or REPLACE(col, 'a', 'b')
            if kw == "REPLACE":
                # Check for CREATE OR REPLACE or standalone REPLACE TABLE
                if re.search(r"\bCREATE\s+(?:OR\s+REPLACE\s+)?", cleaned_sql, re.IGNORECASE) or \
                   re.search(r"\bREPLACE\s+(?:TABLE|VIEW|PROCEDURE)\b", cleaned_sql, re.IGNORECASE):
                    violations.append(f"Forbidden DDL operation: CREATE OR REPLACE.")
                continue

            if pattern.search(cleaned_sql):
                violations.append(f"Forbidden keyword '{kw}' detected in query.")

        # 5. Extract tables accessed
        tables = self.extract_tables(cleaned_sql)

        # If any violations found so far, reject immediately
        if violations:
            logger.warning(f"SQL validation failed: {violations}\nQuery: {sql}")
            return SQLValidationResult(
                is_valid=False,
                sanitized_sql="",
                tables_accessed=tables,
                violation_reasons=violations,
                is_readonly=False,
            )

        # 6. Enforce safe LIMIT
        limit_match = LIMIT_PATTERN.search(cleaned_sql)
        has_limit = False
        injected_limit = None
        effective_limit = min(request_limit or self.default_limit, self.max_allowed_limit)

        if limit_match:
            has_limit = True
            current_limit = int(limit_match.group(1))
            if current_limit > self.max_allowed_limit:
                # Clamp limit to max_allowed_limit
                cleaned_sql = LIMIT_PATTERN.sub(f"LIMIT {self.max_allowed_limit}", cleaned_sql)
                injected_limit = self.max_allowed_limit
        else:
            # Append safe default LIMIT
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
