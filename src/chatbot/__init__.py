"""
src/chatbot
Simplified, modular Fraud Investigation Copilot package.
"""

from .copilot import (
    CopilotChatMessage,
    CopilotClarificationOption,
    CopilotRequest,
    CopilotResponse,
    FraudCopilotService,
    get_copilot_service,
)
from .routes import router as copilot_router

__version__ = "2.0.0"

__all__ = [
    "CopilotChatMessage",
    "CopilotClarificationOption",
    "CopilotRequest",
    "CopilotResponse",
    "FraudCopilotService",
    "get_copilot_service",
    "copilot_router",
]
