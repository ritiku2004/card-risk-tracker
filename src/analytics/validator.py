"""
src/analytics/validator.py
Backward-compatible adapter delegating SQL safety validation to src.chatbot.query_generation.
"""

from src.chatbot.query_generation.validator import SQLSafetyValidator, SQLValidationResult

__all__ = ["SQLSafetyValidator", "SQLValidationResult"]
