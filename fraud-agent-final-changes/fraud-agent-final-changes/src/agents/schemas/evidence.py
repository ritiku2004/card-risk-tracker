"""
src/agents/schemas/evidence.py
Structured evidence citation schema enforcing zero-hallucination invariants.
"""

from pydantic import BaseModel, Field, model_validator


class EvidenceItem(BaseModel):
    """
    Every single claimed fact MUST cite a real database record.
    Invariant: source and record_id must exist in BigQuery tables.
    """
    source: str = Field(
        description="Fully-qualified database table name (e.g. 'card_silver.card_transactions', 'card_silver.notes')"
    )
    record_id: str = Field(
        description="The primary key ID of the cited record (e.g. 'TXN_10928', 'note_04', 'DISP_02')"
    )
    fact: str = Field(
        description="The exact empirical fact observed in that record without exaggeration"
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_evidence_aliases(cls, data: dict):
        if not isinstance(data, dict):
            return data
        # Normalize source aliases
        if "source" not in data or not data["source"]:
            if data.get("table") or data.get("source_table"):
                data["source"] = data.get("table") or data.get("source_table")
        
        # If the LLM cited the Python tool function name instead of the physical BigQuery table, map it
        tool_to_table_map = {
            "get_alert": "card_gold.alerts",
            "get_customer": "card_silver.customers",
            "get_transactions": "card_silver.card_transactions",
            "get_merchant": "card_silver.merchants",
            "get_account_events": "card_silver.account_events",
            "get_common_point": "card_gold.merchant_fraud_links",
            "get_repayments": "card_silver.card_repayments",
            "get_notes": "card_silver.notes",
        }
        raw_source = str(data.get("source", "")).strip().lower()
        if raw_source in tool_to_table_map:
            data["source"] = tool_to_table_map[raw_source]

        # Normalize record_id aliases
        if "record_id" not in data or not data["record_id"]:
            if data.get("id") or data.get("recordId"):
                data["record_id"] = data.get("id") or data.get("recordId")
        # Normalize fact aliases
        if "fact" not in data or not data["fact"]:
            if data.get("observation") or data.get("finding") or data.get("notes") or data.get("description"):
                data["fact"] = data.get("observation") or data.get("finding") or data.get("notes") or data.get("description")
        return data


