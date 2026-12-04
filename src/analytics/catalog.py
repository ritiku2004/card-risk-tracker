"""
src/analytics/catalog.py
Backward-compatible MetadataCatalog backed by src.chatbot.knowledge.SchemaKnowledgeRepository
(loaded once from schema_context.yaml instead of querying BigQuery INFORMATION_SCHEMA).
"""

import logging
from typing import Dict, List, Optional

from src.analytics.models import ColumnMetadata, TableMetadata
from src.chatbot.knowledge import SchemaKnowledgeRepository, get_schema_repository
from src.warehouse.bq_client import BigQueryWarehouseClient

logger = logging.getLogger("card_risk.analytics.catalog")


def _build_table_metadata_map(repo: SchemaKnowledgeRepository) -> Dict[str, TableMetadata]:
    out: Dict[str, TableMetadata] = {}
    for full_name, tbl in repo.tables.items():
        out[full_name] = TableMetadata(
            table_id=tbl.table_id,
            dataset_id=tbl.dataset_id,
            full_table_name=tbl.full_table_name,
            description=tbl.description,
            business_name=tbl.business_name,
            business_synonyms=list(tbl.business_synonyms),
            common_joins=list(tbl.common_joins) or None,
            columns=[
                ColumnMetadata(
                    name=c.name,
                    data_type=c.data_type,
                    description=c.description,
                    is_partition_key=c.is_partition_key,
                    is_clustering_key=c.is_clustering_key,
                    sample_values=c.sample_values,
                )
                for c in tbl.columns
            ],
        )
    return out


BUILTIN_TABLE_CATALOG: Dict[str, TableMetadata] = _build_table_metadata_map(get_schema_repository())


class MetadataCatalog:
    """Schema Catalog backed by centralized schema_context.yaml repository."""

    def __init__(self, custom_tables: Optional[Dict[str, TableMetadata]] = None):
        self._repo = get_schema_repository()
        self.tables: Dict[str, TableMetadata] = custom_tables or _build_table_metadata_map(self._repo)
        self._synonym_index: Dict[str, List[str]] = {}
        self._build_synonym_index()

    def _build_synonym_index(self) -> None:
        self._synonym_index.clear()
        for table_name, meta in self.tables.items():
            for syn in meta.business_synonyms:
                clean_syn = syn.lower().strip()
                self._synonym_index.setdefault(clean_syn, []).append(table_name)

    def find_relevant_tables(self, question: str) -> List[TableMetadata]:
        matched_table_names = set()
        q_lower = question.lower()
        for syn, table_list in self._synonym_index.items():
            if syn in q_lower:
                matched_table_names.update(table_list)
        for table_name, meta in self.tables.items():
            if meta.table_id in q_lower or meta.business_name.lower() in q_lower:
                matched_table_names.add(table_name)
            for col in meta.columns:
                if col.name in q_lower:
                    matched_table_names.add(table_name)
        if not matched_table_names:
            matched_table_names = {
                "card_silver.customers",
                "card_silver.card_transactions",
                "card_gold.monthly_card_summary",
                "card_gold.alerts",
            }
        return [self.tables[t] for t in matched_table_names if t in self.tables]

    def get_schema_prompt_context(self, question: Optional[str] = None) -> str:
        target_tables = self.find_relevant_tables(question) if question else list(self.tables.values())
        lines = ["AVAILABLE BIGQUERY TABLES & SCHEMAS:"]
        for t in target_tables:
            lines.append(f"\nTable: `{t.full_table_name}` ({t.business_name})")
            lines.append(f"Description: {t.description}")
            lines.append("Columns:")
            for c in t.columns:
                part_tag = " [PARTITION KEY]" if c.is_partition_key else ""
                lines.append(f"  - {c.name} ({c.data_type}): {c.description}{part_tag}")
            if t.common_joins:
                lines.append("Common Joins:")
                for j in t.common_joins:
                    lines.append(f"  * {j}")
        return "\n".join(lines)

    def load_from_bigquery(
        self,
        datasets: Optional[List[str]] = None,
        client: Optional[BigQueryWarehouseClient] = None,
    ) -> int:
        """No-op returning cached schema_context.yaml table count to avoid INFORMATION_SCHEMA queries."""
        return len(self.tables)

    def refresh_from_bigquery(self, client: Optional[BigQueryWarehouseClient] = None) -> int:
        return self.load_from_bigquery(client=client)


_metadata_catalog_instance: Optional[MetadataCatalog] = None


def get_metadata_catalog() -> MetadataCatalog:
    global _metadata_catalog_instance
    if _metadata_catalog_instance is None:
        _metadata_catalog_instance = MetadataCatalog()
    return _metadata_catalog_instance
