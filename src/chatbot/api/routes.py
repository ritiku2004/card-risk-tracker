"""
src/chatbot/api/routes.py
FastAPI router exposing next-generation Fraud Investigation Copilot endpoints:
chat, autonomous investigation, context resolution, reporting, audit trail,
observability metrics, and knowledge repositories.
"""

from typing import Any, Literal, Optional
from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.chatbot.agents import CopilotRequest, CopilotResponse, get_copilot_service
from src.chatbot.context import UIContextInput
from src.chatbot.knowledge import (
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
    get_schema_repository,
)

router = APIRouter(prefix="/api/copilot", tags=["Fraud Investigation Copilot"])


def _header_str(val: Any) -> Optional[str]:
    return val if isinstance(val, str) and val.strip() else None


class InvestigateRequest(BaseModel):
    alert_id: Optional[str] = None
    customer_id: Optional[str] = None
    question: str = Field(default="Investigate this alert", min_length=1, max_length=2000)
    ui_context: Optional[UIContextInput] = None
    session_id: Optional[str] = "default"
    user_id: Optional[str] = None
    user_role: Optional[str] = None


class ReportRequest(BaseModel):
    report_type: Literal["weekly", "executive", "customer", "sar"] = "weekly"
    customer_id: Optional[str] = None
    alert_id: Optional[str] = None
    ui_context: Optional[UIContextInput] = None
    user_id: Optional[str] = None
    user_role: Optional[str] = None


@router.post("/chat", response_model=CopilotResponse)
def copilot_chat(
    request: CopilotRequest,
    x_user_id: Optional[str] = Header(default=None),
    x_user_role: Optional[str] = Header(default=None),
) -> CopilotResponse:
    """Unified Copilot endpoint supporting Standalone & Context-Aware modes."""
    service = get_copilot_service()
    uid = _header_str(x_user_id)
    urole = _header_str(x_user_role)
    if uid and not request.user_id:
        request.user_id = uid
    if urole:
        request.user_role = urole
    return service.process_request(request)


@router.post("/investigate", response_model=CopilotResponse)
def copilot_investigate(
    request: InvestigateRequest,
    x_user_id: Optional[str] = Header(default=None),
    x_user_role: Optional[str] = Header(default=None),
) -> CopilotResponse:
    """Triggers autonomous 6-step investigation using UI or entity context."""
    service = get_copilot_service()
    ui_ctx = request.ui_context or UIContextInput(
        page_type="alert_details" if request.alert_id else ("customer_profile" if request.customer_id else "standalone"),
        alert_id=request.alert_id,
        customer_id=request.customer_id,
    )
    chat_req = CopilotRequest(
        question=request.question,
        session_id=request.session_id,
        ui_context=ui_ctx,
        user_id=_header_str(x_user_id) or request.user_id or "analyst_user",
        user_role=_header_str(x_user_role) or request.user_role or "analyst",
    )
    return service.process_request(chat_req)


@router.post("/context")
def copilot_resolve_context(ui_context: UIContextInput):
    """Builds and returns SharedInvestigationContext for the active UI screen."""
    service = get_copilot_service()
    shared = service.context_engine.build_context(ui_context=ui_context)
    return JSONResponse(content=shared.model_dump())


@router.post("/reports")
def copilot_generate_report(
    request: ReportRequest,
    x_user_id: Optional[str] = Header(default=None),
    x_user_role: Optional[str] = Header(default=None),
):
    """Generates Weekly, Executive, Customer, or SAR reports."""
    service = get_copilot_service()
    principal = service.guardrails.resolve_user(
        user_id=_header_str(x_user_id) or request.user_id,
        role=_header_str(x_user_role) or request.user_role,
    )
    auth = service.guardrails.authorize_action(principal, "report")
    if not auth.allowed:
        raise HTTPException(status_code=403, detail=auth.reason)

    ui_ctx = request.ui_context or UIContextInput(
        page_type="alert_details" if request.alert_id else ("customer_profile" if request.customer_id else "standalone"),
        alert_id=request.alert_id,
        customer_id=request.customer_id,
    )
    shared = service.context_engine.build_context(ui_context=ui_ctx)
    report = service.report_generator.generate(
        report_type=request.report_type,
        context=shared,
        customer_id=request.customer_id or shared.customer.customer_id,
        principal=principal,
    )
    return JSONResponse(content=report.model_dump())


@router.get("/audit")
def copilot_audit_trail(
    limit: int = Query(50, ge=1, le=200),
    alert_id: Optional[str] = None,
    customer_id: Optional[str] = None,
    x_user_id: Optional[str] = Header(default=None),
    x_user_role: Optional[str] = Header(default="analyst"),
):
    """Lists traceable investigation audit records."""
    service = get_copilot_service()
    principal = service.guardrails.resolve_user(user_id=_header_str(x_user_id), role=_header_str(x_user_role) or "analyst")
    auth = service.guardrails.authorize_action(principal, "audit")
    if not auth.allowed:
        raise HTTPException(status_code=403, detail=auth.reason)
    records = service.audit_store.list_records(limit=limit, alert_id=alert_id, customer_id=customer_id)
    return JSONResponse(content={"audit_records": [r.model_dump() for r in records]})


@router.get("/audit/{audit_id}")
def copilot_audit_detail(
    audit_id: str,
    x_user_id: Optional[str] = Header(default=None),
    x_user_role: Optional[str] = Header(default="analyst"),
):
    """Fetches a single full investigation audit record."""
    service = get_copilot_service()
    principal = service.guardrails.resolve_user(user_id=_header_str(x_user_id), role=_header_str(x_user_role) or "analyst")
    auth = service.guardrails.authorize_action(principal, "audit")
    if not auth.allowed:
        raise HTTPException(status_code=403, detail=auth.reason)
    rec = service.audit_store.get_record(audit_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Audit record '{audit_id}' not found.")
    return JSONResponse(content=rec.model_dump())


@router.get("/metrics")
def copilot_observability_metrics(limit: int = Query(50, ge=1, le=200)):
    """Returns Copilot cost, latency, and investigation observability metrics."""
    service = get_copilot_service()
    return JSONResponse(
        content={
            "summary": service.observability.summary(),
            "traces": [t.model_dump() for t in service.observability.list_traces(limit=limit)],
        }
    )


@router.get("/knowledge/schema")
def copilot_knowledge_schema():
    """Returns schema knowledge loaded from schema_context.yaml."""
    repo = get_schema_repository()
    return JSONResponse(
        content={
            "tables": [t.model_dump() for t in repo.tables.values()],
            "relationships": [r.model_dump(by_alias=True) for r in repo.relationships],
        }
    )


@router.get("/knowledge/fraud-patterns")
def copilot_knowledge_fraud_patterns():
    """Returns domain fraud pattern repository."""
    kb = get_fraud_knowledge_base()
    return JSONResponse(content={"fraud_patterns": [p.model_dump() for p in kb.list_patterns()]})


@router.get("/knowledge/rules")
def copilot_knowledge_rules():
    """Returns rule intelligence repository."""
    repo = get_rule_intelligence_repository()
    return JSONResponse(content={"rules": [r.model_dump() for r in repo.list_rules()]})
