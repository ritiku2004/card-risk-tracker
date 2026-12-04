"""
tests/test_metadata_catalog.py
Unit tests for MetadataCatalog: schema awareness, business synonyms,
and prompt context generation.
"""

import pytest
from src.analytics.catalog import MetadataCatalog, BUILTIN_TABLE_CATALOG


@pytest.fixture
def catalog():
    return MetadataCatalog()


def test_catalog_contains_medallion_tables(catalog):
    assert "card_silver.customers" in catalog.tables
    assert "card_silver.card_transactions" in catalog.tables
    assert "card_gold.monthly_card_summary" in catalog.tables
    assert "card_gold.alerts" in catalog.tables


def test_business_synonyms_mapping(catalog):
    # 'customer' maps to customers table
    cust_tables = catalog.find_relevant_tables("Show customer details for 12345")
    table_names = [t.full_table_name for t in cust_tables]
    assert "card_silver.customers" in table_names

    # 'revenue' or 'spend' maps to transactions or monthly summary
    rev_tables = catalog.find_relevant_tables("Show top spenders this month")
    rev_names = [t.full_table_name for t in rev_tables]
    assert "card_silver.card_transactions" in rev_names or "card_gold.monthly_card_summary" in rev_names

    # 'dispute' maps to disputes table
    disp_tables = catalog.find_relevant_tables("How many disputes were filed?")
    disp_names = [t.full_table_name for t in disp_tables]
    assert "card_silver.disputes" in disp_names

    # 'policy' or 'alert' maps to alerts table
    alert_tables = catalog.find_relevant_tables("Show active policies")
    alert_names = [t.full_table_name for t in alert_tables]
    assert "card_gold.alerts" in alert_names


def test_schema_prompt_context_generation(catalog):
    context = catalog.get_schema_prompt_context("customer credit limit")
    assert "AVAILABLE BIGQUERY TABLES & SCHEMAS:" in context
    assert "card_silver.customers" in context
    assert "credit_limit" in context
    assert "PARTITION KEY" in context or "Columns:" in context
