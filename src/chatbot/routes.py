"""
src/chatbot/routes.py
FastAPI endpoints for the Fraud Investigation Copilot (/api/copilot/*).
"""

from typing import Literal, Optional
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from src.chatbot.context import UIContextInput
from src.chatbot.copilot import CopilotRequest, CopilotResponse, get_copilot_service
from src.chatbot.knowledge import (
    get_fraud_knowledge_base,
    get_rule_intelligence_repository,
    get_schema_repository,
)
from src.chatbot.sql_engine import SQLSafetyValidator

router = APIRouter(prefix="/api/copilot", tags=["Fraud Investigation Copilot"])


class InvestigateRequest(BaseModel):
    alert_id: Optional[str] = None
    customer_id: Optional[str] = None
    question: str = Field(default="Investigate this alert", min_length=1, max_length=2000)
    ui_context: Optional[UIContextInput] = None
    session_id: Optional[str] = "default"


class ReportRequest(BaseModel):
    report_type: Literal["weekly", "executive", "customer", "sar"] = "weekly"
    customer_id: Optional[str] = None
    alert_id: Optional[str] = None
    ui_context: Optional[UIContextInput] = None


class ValidateSqlRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=5000)
    request_limit: Optional[int] = Field(default=100, ge=1, le=500)


@router.post("/chat", response_model=CopilotResponse)
def copilot_chat(request: CopilotRequest) -> CopilotResponse:
    return get_copilot_service().process_request(request)


@router.post("/investigate", response_model=CopilotResponse)
def copilot_investigate(request: InvestigateRequest) -> CopilotResponse:
    ui_ctx = request.ui_context or UIContextInput(
        page_type="alert_details" if request.alert_id else ("customer_profile" if request.customer_id else "standalone"),
        alert_id=request.alert_id,
        customer_id=request.customer_id,
    )
    return get_copilot_service().process_request(
        CopilotRequest(question=request.question, session_id=request.session_id, ui_context=ui_ctx)
    )


@router.post("/context")
def copilot_resolve_context(ui_context: UIContextInput):
    shared = get_copilot_service().context_engine.build_context(ui_context=ui_context)
    return JSONResponse(content=shared.model_dump())


@router.post("/reports")
def copilot_generate_report(request: ReportRequest):
    service = get_copilot_service()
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
    )
    return JSONResponse(content=report.model_dump())


@router.get("/audit")
def copilot_audit_trail(
    limit: int = Query(50, ge=1, le=200),
    alert_id: Optional[str] = None,
    customer_id: Optional[str] = None,
):
    records = get_copilot_service().audit_store.list_records(limit=limit, alert_id=alert_id, customer_id=customer_id)
    return JSONResponse(content={"audit_records": [r.model_dump() for r in records]})


@router.get("/audit/{audit_id}")
def copilot_audit_detail(audit_id: str):
    rec = get_copilot_service().audit_store.get_record(audit_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Audit record '{audit_id}' not found.")
    return JSONResponse(content=rec.model_dump())


@router.get("/metrics")
def copilot_observability_metrics(limit: int = Query(50, ge=1, le=200)):
    service = get_copilot_service()
    return JSONResponse(
        content={
            "summary": service.observability.summary(),
            "traces": [t.model_dump() for t in service.observability.list_traces(limit=limit)],
        }
    )


@router.post("/validate-sql")
def copilot_validate_sql(request: ValidateSqlRequest):
    res = SQLSafetyValidator().validate(request.sql, request_limit=request.request_limit or 100)
    return JSONResponse(content=res.model_dump())


@router.get("/knowledge/schema")
def copilot_knowledge_schema():
    repo = get_schema_repository()
    return JSONResponse(
        content={
            "tables": [t.model_dump() for t in repo.tables.values()],
            "relationships": [r.model_dump(by_alias=True) for r in repo.relationships],
        }
    )


@router.get("/knowledge/fraud-patterns")
def copilot_knowledge_fraud_patterns():
    return JSONResponse(content={"fraud_patterns": [p.model_dump() for p in get_fraud_knowledge_base().list_patterns()]})


@router.get("/knowledge/rules")
def copilot_knowledge_rules():
    return JSONResponse(content={"rules": [r.model_dump() for r in get_rule_intelligence_repository().list_rules()]})
