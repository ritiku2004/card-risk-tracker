"""
src/chatbot/knowledge/loader.py
YAML-driven knowledge repositories loaded once at startup:
- SchemaKnowledgeRepository (schema_context.yaml)
- FraudKnowledgeBase (fraud_patterns.yaml)
- RuleIntelligenceRepository (rule_intelligence.yaml + config/rule_config.csv)
"""

import csv
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import yaml
from pydantic import BaseModel, Field

logger = logging.getLogger("card_risk.chatbot.knowledge")

KNOWLEDGE_DIR = Path(__file__).resolve().parent
DEFAULT_SCHEMA_PATH = KNOWLEDGE_DIR / "schema_context.yaml"
DEFAULT_FRAUD_KB_PATH = KNOWLEDGE_DIR / "fraud_patterns.yaml"
DEFAULT_RULE_INT_PATH = KNOWLEDGE_DIR / "rule_intelligence.yaml"
DEFAULT_RULE_CSV_PATH = Path(__file__).resolve().parents[3] / "config" / "rule_config.csv"


class ColumnSchema(BaseModel):
    name: str
    data_type: str
    description: str
    is_primary_key: bool = False
    is_partition_key: bool = False
    is_clustering_key: bool = False
    pii_type: Optional[str] = None


class TableSchema(BaseModel):
    table_id: str
    dataset_id: str
    full_table_name: str
    business_name: str
    description: str
    primary_keys: List[str] = Field(default_factory=list)
    partition_keys: List[str] = Field(default_factory=list)
    clustering_keys: List[str] = Field(default_factory=list)
    business_synonyms: List[str] = Field(default_factory=list)
    common_joins: List[str] = Field(default_factory=list)
    columns: List[ColumnSchema] = Field(default_factory=list)


class RelationshipSchema(BaseModel):
    source: str = Field(alias="from")
    target: str = Field(alias="to")
    type: str = "many_to_one"
    description: str = ""

    model_config = {"populate_by_name": True}


class FraudPattern(BaseModel):
    id: str
    name: str
    aliases: List[str] = Field(default_factory=list)
    mapped_rules: List[str] = Field(default_factory=list)
    description: str
    common_indicators: List[str] = Field(default_factory=list)
    investigation_checklist: List[str] = Field(default_factory=list)
    evidence_collection_strategy: List[str] = Field(default_factory=list)
    sql_investigation_patterns: List[str] = Field(default_factory=list)


class RuleIntelligence(BaseModel):
    rule_id: str
    rule_name: str
    display_name: str
    description: str
    fraud_types: List[str] = Field(default_factory=list)
    investigation_strategy: Dict[str, List[str]] = Field(default_factory=dict)
    possible_outcomes: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    root_cause_explanations: Dict[str, str] = Field(default_factory=dict)
    configured_parameters: List[Dict[str, str]] = Field(default_factory=list)


class SchemaKnowledgeRepository:
    """Loads schema_context.yaml once at startup (avoids querying INFORMATION_SCHEMA)."""

    def __init__(self, yaml_path: Optional[Path] = None):
        self.yaml_path = Path(yaml_path) if yaml_path else DEFAULT_SCHEMA_PATH
        self.tables: Dict[str, TableSchema] = {}
        self.relationships: List[RelationshipSchema] = []
        self._synonym_index: Dict[str, List[str]] = {}
        self._load()

    def _load(self) -> None:
        if not self.yaml_path.exists():
            logger.warning(f"Schema YAML not found at {self.yaml_path}")
            return
        with open(self.yaml_path, "r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}

        for rel in raw.get("relationships", []):
            self.relationships.append(RelationshipSchema(**rel))

        for full_name, tdata in (raw.get("tables") or {}).items():
            cols = [ColumnSchema(**c) for c in tdata.get("columns", [])]
            self.tables[full_name] = TableSchema(
                table_id=tdata.get("table_id", full_name.split(".")[-1]),
                dataset_id=tdata.get("dataset_id", full_name.split(".")[0]),
                full_table_name=full_name,
                business_name=tdata.get("business_name", full_name),
                description=tdata.get("description", ""),
                primary_keys=tdata.get("primary_keys", []),
                partition_keys=tdata.get("partition_keys", []),
                clustering_keys=tdata.get("clustering_keys", []),
                business_synonyms=tdata.get("business_synonyms", []),
                common_joins=tdata.get("common_joins", []),
                columns=cols,
            )

        for full_name, table in self.tables.items():
            for syn in table.business_synonyms:
                key = syn.lower().strip()
                if key:
                    self._synonym_index.setdefault(key, []).append(full_name)

    def get_table(self, name: str) -> Optional[TableSchema]:
        if name in self.tables:
            return self.tables[name]
        lower = name.lower().strip()
        for full_name, tbl in self.tables.items():
            if tbl.table_id.lower() == lower or full_name.lower() == lower:
                return tbl
        return None

    def find_relevant_tables(self, query_text: str) -> List[TableSchema]:
        matched: Set[str] = set()
        q_lower = (query_text or "").lower()

        for syn, table_names in self._synonym_index.items():
            if syn in q_lower:
                matched.update(table_names)

        for full_name, meta in self.tables.items():
            if meta.table_id.lower() in q_lower or meta.business_name.lower() in q_lower:
                matched.add(full_name)
            for col in meta.columns:
                if col.name.lower() in q_lower:
                    matched.add(full_name)

        if not matched:
            matched = {
                "card_silver.customers",
                "card_silver.card_transactions",
                "card_gold.monthly_card_summary",
                "card_gold.alerts",
            }
        return [self.tables[t] for t in sorted(matched) if t in self.tables]

    def get_schema_prompt_context(self, query_text: Optional[str] = None) -> str:
        target_tables = self.find_relevant_tables(query_text) if query_text else list(self.tables.values())
        lines = ["AVAILABLE BIGQUERY TABLES & SCHEMAS (from schema_context.yaml):"]
        selected_names = {t.full_table_name for t in target_tables}

        for t in target_tables:
            lines.append(f"\nTable: `{t.full_table_name}` ({t.business_name})")
            lines.append(f"Description: {t.description}")
            if t.primary_keys:
                lines.append(f"Primary Keys: {', '.join(t.primary_keys)}")
            if t.partition_keys:
                lines.append(f"Partition Keys: {', '.join(t.partition_keys)}")
            lines.append("Columns:")
            for c in t.columns:
                tags = []
                if c.is_primary_key:
                    tags.append("PK")
                if c.is_partition_key:
                    tags.append("PARTITION KEY")
                if c.is_clustering_key:
                    tags.append("CLUSTERING KEY")
                tag_str = f" [{', '.join(tags)}]" if tags else ""
                lines.append(f"  - {c.name} ({c.data_type}): {c.description}{tag_str}")

        rels = [
            r for r in self.relationships
            if ".".join(r.source.split(".")[:2]) in selected_names
            or ".".join(r.target.split(".")[:2]) in selected_names
        ]
        if rels:
            lines.append("\nTable Relationships:")
            for r in rels:
                lines.append(f"  - {r.source} -> {r.target} ({r.type})")

        return "\n".join(lines)


class FraudKnowledgeBase:
    """Loads fraud typologies, common indicators, checklists, and SQL patterns."""

    def __init__(self, yaml_path: Optional[Path] = None):
        self.yaml_path = Path(yaml_path) if yaml_path else DEFAULT_FRAUD_KB_PATH
        self.patterns: Dict[str, FraudPattern] = {}
        if self.yaml_path.exists():
            with open(self.yaml_path, "r", encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
            for item in raw.get("fraud_patterns", []):
                pat = FraudPattern(**item)
                self.patterns[pat.id] = pat

    def list_patterns(self) -> List[FraudPattern]:
        return list(self.patterns.values())

    def get_pattern(self, name_or_id: str) -> Optional[FraudPattern]:
        key = (name_or_id or "").strip().lower()
        for pid, pat in self.patterns.items():
            if pid.lower() == key or pat.name.lower() == key or any(a.lower() == key for a in pat.aliases):
                return pat
        return None

    def match_patterns(self, text: str, rule_id: Optional[str] = None) -> List[FraudPattern]:
        q = (text or "").lower()
        rule_upper = (rule_id or "").strip().upper()
        matched: List[FraudPattern] = []
        for pat in self.patterns.values():
            by_rule = bool(rule_upper and any(r.upper() == rule_upper for r in pat.mapped_rules))
            by_text = (
                pat.name.lower() in q
                or pat.id.lower().replace("_", " ") in q
                or any(a.lower() in q for a in pat.aliases)
            )
            if by_rule or by_text:
                matched.append(pat)
        return matched


class RuleIntelligenceRepository:
    """Loads fraud rule strategies, outcomes, and root-cause narratives."""

    def __init__(self, yaml_path: Optional[Path] = None, csv_path: Optional[Path] = None):
        self.yaml_path = Path(yaml_path) if yaml_path else DEFAULT_RULE_INT_PATH
        self.csv_path = Path(csv_path) if csv_path else DEFAULT_RULE_CSV_PATH
        self.rules: Dict[str, RuleIntelligence] = {}

        if self.yaml_path.exists():
            with open(self.yaml_path, "r", encoding="utf-8") as f:
                raw = yaml.safe_load(f) or {}
            for rid, rdata in (raw.get("rules") or {}).items():
                self.rules[rid.upper()] = RuleIntelligence(**rdata)

        if self.csv_path.exists():
            try:
                with open(self.csv_path, "r", encoding="utf-8") as f:
                    for row in csv.DictReader(f):
                        rid = (row.get("rule_id") or "").strip().upper()
                        if rid in self.rules:
                            self.rules[rid].configured_parameters.append(
                                {
                                    "parameter": row.get("parameter", ""),
                                    "value": row.get("value", ""),
                                    "description": row.get("description", ""),
                                }
                            )
            except Exception as e:
                logger.warning(f"Failed loading rule_config.csv: {e}")

    def get_rule(self, rule_id: str) -> Optional[RuleIntelligence]:
        key = (rule_id or "").strip().upper()
        if key in self.rules:
            return self.rules[key]
        for rule in self.rules.values():
            if rule.rule_name.upper() == key or rule.display_name.upper() == key:
                return rule
        return None

    def list_rules(self) -> List[RuleIntelligence]:
        return list(self.rules.values())


@lru_cache(maxsize=1)
def get_schema_repository() -> SchemaKnowledgeRepository:
    return SchemaKnowledgeRepository()


@lru_cache(maxsize=1)
def get_fraud_knowledge_base() -> FraudKnowledgeBase:
    return FraudKnowledgeBase()


@lru_cache(maxsize=1)
def get_rule_intelligence_repository() -> RuleIntelligenceRepository:
    return RuleIntelligenceRepository()
