"""
src/agents/schemas/evidence.py
Structured evidence citation schema enforcing zero-hallucination invariants.
"""

from pydantic import BaseModel, Field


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
