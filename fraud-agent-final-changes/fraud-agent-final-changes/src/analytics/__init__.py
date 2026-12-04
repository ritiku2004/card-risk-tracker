"""
src/analytics/__init__.py
Card Risk Tracker - AI Analyst Chatbot Package.
Provides dedicated read-only BigQuery access, SQL safety validation,
metadata catalog services, and conversational analytics orchestration.
"""

from .models import (
    AnalystChatRequest,
    AnalystChatResponse,
    ConversationMessage,
    ClarificationOption,
    SQLValidationResult,
    QueryExecutionMetric,
    TableMetadata,
    ColumnMetadata,
)
from .validator import SQLSafetyValidator
from .client import AnalyticsBigQueryClient, get_analytics_bq_client
from .catalog import MetadataCatalog, get_metadata_catalog
from .service import AnalystChatService, get_analyst_service

__all__ = [
    "AnalystChatRequest",
    "AnalystChatResponse",
    "ConversationMessage",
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
