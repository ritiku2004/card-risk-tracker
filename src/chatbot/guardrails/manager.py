"""
src/chatbot/guardrails/manager.py
Unified Guardrails Manager coordinating prompt security, RBAC, and PII masking.
"""

from typing import Any, Dict, List, Optional

from src.chatbot.knowledge import get_schema_repository
from .injection import PromptInjectionGuard, PromptSecurityResult
from .pii import PIIMasker
from .rbac import AccessController, AuthorizationResult, UserPrincipal


class GuardrailsManager:
    """Facade enforcing prompt injection protection, RBAC, and PII masking."""

    def __init__(self):
        self.injection_guard = PromptInjectionGuard()
        self.access_controller = AccessController()
        self.pii_masker = PIIMasker()

    def resolve_user(self, user_id: Optional[str] = None, role: Optional[str] = None) -> UserPrincipal:
        return self.access_controller.resolve_principal(user_id=user_id, role=role)

    def validate_user_input(self, text: str) -> PromptSecurityResult:
        return self.injection_guard.inspect(text)

    def authorize_action(self, principal: UserPrincipal, action: str) -> AuthorizationResult:
        return self.access_controller.check_action(principal, action)

    def authorize_tables(self, principal: UserPrincipal, tables: List[str]) -> AuthorizationResult:
        return self.access_controller.check_tables_access(principal, tables)

    def allowed_tables(self, principal: UserPrincipal):
        return self.access_controller.allowed_tables_for(principal)

    def mask_rows(self, rows: List[Dict[str, Any]], tables_accessed: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        hints: Dict[str, str] = {}
        repo = get_schema_repository()
        for tname in tables_accessed or []:
            tbl = repo.get_table(tname)
            if tbl:
                for col in tbl.columns:
                    if col.pii_type:
                        hints[col.name.lower()] = col.pii_type
        return self.pii_masker.mask_rows(rows, column_pii_hints=hints)

    def mask_text(self, text: str) -> str:
        return self.pii_masker.mask_text(text)

    def mask_record(self, record: Dict[str, Any]) -> Dict[str, Any]:
        return self.pii_masker.mask_record(record)
