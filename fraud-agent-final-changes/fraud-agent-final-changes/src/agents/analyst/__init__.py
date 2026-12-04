"""
src/agents/analyst/__init__.py
Alias exposing the AI Analyst Chatbot through the src.agents namespace.
"""

from src.analytics import (
    AnalystChatRequest,
    AnalystChatResponse,
    ClarificationOption,
    SQLValidationResult,
    QueryExecutionMetric,
    TableMetadata,
    ColumnMetadata,
    SQLSafetyValidator,
    AnalyticsBigQueryClient,
    get_analytics_bq_client,
    MetadataCatalog,
    get_metadata_catalog,
    AnalystChatService,
    get_analyst_service,
)

__all__ = [
    "AnalystChatRequest",
    "AnalystChatResponse",
    "ClarificationOption",
    "SQLValidationResult",
    "QueryExecutionMetric",
    "TableMetadata",
    "ColumnMetadata",
    "SQLSafetyValidator",
    "AnalyticsBigQueryClient",
    "get_analytics_bq_client",
    "MetadataCatalog",
    "get_metadata_catalog",
    "AnalystChatService",
    "get_analyst_service",
]
