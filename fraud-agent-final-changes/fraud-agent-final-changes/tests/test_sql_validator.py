"""
tests/test_sql_validator.py
Unit tests for SQLSafetyValidator: read-only verification, DDL/DML blocking,
injection protection, comment handling, and safe LIMIT injection.
"""

import pytest
from src.analytics.validator import SQLSafetyValidator


@pytest.fixture
def validator():
    return SQLSafetyValidator(max_allowed_limit=500, default_limit=100)


def test_valid_select_query(validator):
    sql = "SELECT customer_id, full_name, credit_limit FROM card_silver.customers WHERE home_city = 'DEL'"
    res = validator.validate(sql)
    assert res.is_valid is True
    assert res.is_readonly is True
    assert "LIMIT 100" in res.sanitized_sql
    assert "card_silver.customers" in res.tables_accessed
    assert len(res.violation_reasons) == 0


def test_valid_with_cte_query(validator):
    sql = """
    WITH monthly_agg AS (
        SELECT customer_id, SUM(amount) AS total_amt
        FROM card_silver.card_transactions
        GROUP BY customer_id
    )
    SELECT c.customer_id, c.full_name, m.total_amt
    FROM monthly_agg m
    JOIN card_silver.customers c ON m.customer_id = c.customer_id
    ORDER BY m.total_amt DESC
    LIMIT 20
    """
    res = validator.validate(sql)
    assert res.is_valid is True
    assert res.is_readonly is True
    assert "LIMIT 20" in res.sanitized_sql
    assert "card_silver.card_transactions" in res.tables_accessed
    assert "card_silver.customers" in res.tables_accessed


def test_clamps_excessive_limit(validator):
    sql = "SELECT * FROM card_silver.customers LIMIT 10000"
    res = validator.validate(sql)
    assert res.is_valid is True
    assert "LIMIT 500" in res.sanitized_sql
    assert res.injected_limit == 500


@pytest.mark.parametrize(
    "forbidden_sql, expected_keyword",
    [
        ("DELETE FROM card_silver.customers WHERE customer_id = '123'", "DELETE"),
        ("UPDATE card_silver.customers SET credit_limit = 999999", "UPDATE"),
        ("INSERT INTO card_silver.customers (customer_id) VALUES ('NEW')", "INSERT"),
        ("DROP TABLE card_silver.customers", "DROP"),
        ("TRUNCATE TABLE card_silver.card_transactions", "TRUNCATE"),
        ("ALTER TABLE card_silver.customers ADD COLUMN hack STRING", "ALTER"),
        ("CREATE TABLE card_silver.test AS SELECT * FROM card_silver.customers", "CREATE"),
        ("MERGE INTO card_silver.customers USING other ON 1=1 WHEN MATCHED THEN DELETE", "MERGE"),
        ("CALL system.procedure()", "CALL"),
        ("EXECUTE IMMEDIATE 'DROP TABLE card_silver.customers'", "EXECUTE IMMEDIATE"),
    ],
)
def test_blocks_forbidden_operations(validator, forbidden_sql, expected_keyword):
    res = validator.validate(forbidden_sql)
    assert res.is_valid is False
    assert res.is_readonly is False
    assert any(expected_keyword in reason for reason in res.violation_reasons)


def test_blocks_semicolon_multi_statement(validator):
    sql = "SELECT * FROM card_silver.customers; DROP TABLE card_silver.customers;"
    res = validator.validate(sql)
    assert res.is_valid is False
    assert any("Multiple statements" in reason for reason in res.violation_reasons)


def test_strips_comments_and_prevents_evasion(validator):
    # Attempt to hide DROP TABLE inside or after comments
    sql = """
    -- This is a comment
    /* Another multi-line comment */
    SELECT * FROM card_silver.customers
    -- Now let's try to do something sneaky:
    """
    res = validator.validate(sql)
    assert res.is_valid is True

    bad_sql = """
    /* sneaky comment */ DROP TABLE card_silver.customers -- comment
    """
    bad_res = validator.validate(bad_sql)
    assert bad_res.is_valid is False


def test_empty_query_rejected(validator):
    res = validator.validate("   ")
    assert res.is_valid is False
    assert "empty" in res.violation_reasons[0].lower()
