"""
src/agents/prompts/__init__.py
Centralized prompts and playbooks module for Card Risk Investigation Agent.
"""

from .system import SYSTEM_INSTRUCTION
from .playbooks import (
    PLAYBOOK_R1_SPEND_SPIKE,
    PLAYBOOK_R2_TWO_CITIES,
    PLAYBOOK_R3_REPEAT_DISPUTES,
    PLAYBOOK_R4_OVERPAYING,
    ALL_PLAYBOOKS,
)

__all__ = [
    "SYSTEM_INSTRUCTION",
    "PLAYBOOK_R1_SPEND_SPIKE",
    "PLAYBOOK_R2_TWO_CITIES",
    "PLAYBOOK_R3_REPEAT_DISPUTES",
    "PLAYBOOK_R4_OVERPAYING",
    "ALL_PLAYBOOKS",
]
