"""
src/chatbot/guardrails/rbac.py
Role-Based Access Control (RBAC), user authorization, and dataset/table permission enforcement.
"""

from typing import Dict, List, Literal, Optional, Set
from pydantic import BaseModel, Field

from src.chatbot.knowledge import get_schema_repository

UserRole = Literal["admin", "senior_analyst", "analyst", "viewer"]


class UserPrincipal(BaseModel):
    user_id: str = "anonymous_analyst"
    role: UserRole = "analyst"
    allowed_datasets: Set[str] = Field(default_factory=lambda: {"card_silver", "card_gold"})
    can_view_restricted_pii: bool = False
    can_run_investigations: bool = True
    can_generate_reports: bool = True
    can_view_audit_trail: bool = True


ROLE_POLICIES: Dict[str, Dict[str, object]] = {
    "admin": {
        "allowed_datasets": {"card_silver", "card_gold", "card_bronze"},
        "can_view_restricted_pii": False,  # Even admins get masked PII by default in copilot responses
        "can_run_investigations": True,
        "can_generate_reports": True,
        "can_view_audit_trail": True,
    },
    "senior_analyst": {
        "allowed_datasets": {"card_silver", "card_gold"},
        "can_view_restricted_pii": False,
        "can_run_investigations": True,
        "can_generate_reports": True,
        "can_view_audit_trail": True,
    },
    "analyst": {
        "allowed_datasets": {"card_silver", "card_gold"},
        "can_view_restricted_pii": False,
        "can_run_investigations": True,
        "can_generate_reports": True,
        "can_view_audit_trail": True,
    },
    "viewer": {
        "allowed_datasets": {"card_gold"},
        "can_view_restricted_pii": False,
        "can_run_investigations": False,
        "can_generate_reports": True,
        "can_view_audit_trail": False,
    },
}


class AuthorizationResult(BaseModel):
    allowed: bool
    reason: Optional[str] = None
    denied_tables: List[str] = Field(default_factory=list)


class AccessController:
    """Enforces dataset permissions, table sensitivity levels, and action RBAC."""

    @staticmethod
    def resolve_principal(
        user_id: Optional[str] = None,
        role: Optional[str] = None,
    ) -> UserPrincipal:
        norm_role = (role or "analyst").strip().lower()
        if norm_role not in ROLE_POLICIES:
            norm_role = "viewer"
        policy = ROLE_POLICIES[norm_role]
        return UserPrincipal(
            user_id=(user_id or "analyst_session").strip(),
            role=norm_role,  # type: ignore[arg-type]
            allowed_datasets=set(policy["allowed_datasets"]),  # type: ignore[arg-type]
            can_view_restricted_pii=bool(policy["can_view_restricted_pii"]),
            can_run_investigations=bool(policy["can_run_investigations"]),
            can_generate_reports=bool(policy["can_generate_reports"]),
            can_view_audit_trail=bool(policy["can_view_audit_trail"]),
        )

    @staticmethod
    def allowed_tables_for(principal: UserPrincipal) -> Set[str]:
        repo = get_schema_repository()
        allowed: Set[str] = set()
        for full_name, tbl in repo.tables.items():
            if tbl.dataset_id not in principal.allowed_datasets:
                continue
            if tbl.sensitivity == "restricted_pii" and principal.role == "viewer":
                continue
            allowed.add(full_name)
        return allowed

    @classmethod
    def check_tables_access(cls, principal: UserPrincipal, tables_accessed: List[str]) -> AuthorizationResult:
        repo = get_schema_repository()
        denied: List[str] = []
        for tbl_name in tables_accessed:
            clean = tbl_name.strip("`'\" ").lower()
            meta = repo.get_table(clean)
            if meta is None:
                # Extract dataset if prefixed
                dataset = clean.split(".")[0] if "." in clean else ""
                if dataset and dataset not in principal.allowed_datasets:
                    denied.append(clean)
                continue
            if meta.dataset_id not in principal.allowed_datasets:
                denied.append(meta.full_table_name)
            elif meta.sensitivity == "restricted_pii" and principal.role == "viewer":
                denied.append(meta.full_table_name)

        if denied:
            return AuthorizationResult(
                allowed=False,
                reason=f"Role '{principal.role}' is not authorized to access table(s): {', '.join(denied)}",
                denied_tables=denied,
            )
        return AuthorizationResult(allowed=True)

    @staticmethod
    def check_action(principal: UserPrincipal, action: str) -> AuthorizationResult:
        act = action.lower()
        if act == "investigate" and not principal.can_run_investigations:
            return AuthorizationResult(
                allowed=False,
                reason=f"Role '{principal.role}' is not permitted to trigger autonomous investigations.",
            )
        if act == "report" and not principal.can_generate_reports:
            return AuthorizationResult(
                allowed=False,
                reason=f"Role '{principal.role}' is not permitted to generate reports.",
            )
        if act == "audit" and not principal.can_view_audit_trail:
            return AuthorizationResult(
                allowed=False,
                reason=f"Role '{principal.role}' is not permitted to view investigation audit trails.",
            )
        return AuthorizationResult(allowed=True)
