from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.ai import agent, rag, skills, tools
from app.core.security import Principal, get_current_principal, require_roles
from app.db.session import get_db
from app.models.delivery import UserRole
from app.schemas.ai import (
    AuditLogRead,
    CopilotRequest,
    CopilotResponse,
    HitlDecisionRequest,
    PendingActionRead,
    RagQueryRequest,
    RagQueryResponse,
    SkillSummary,
)

router = APIRouter(prefix="/ai", tags=["ai-dispatch-hitl"])


@router.post("/rag/ask", response_model=RagQueryResponse)
def ask_delivery_rag(
    payload: RagQueryRequest,
    db: Annotated[Session, Depends(get_db)],
    _principal: Annotated[Principal, Depends(get_current_principal)],
) -> RagQueryResponse:
    return rag.query_delivery_knowledge(
        db,
        query=payload.query,
        delivery_id=payload.delivery_id,
        limit=payload.limit,
    )


@router.get("/skills", response_model=list[SkillSummary])
def list_available_skills() -> list[SkillSummary]:
    return skills.list_skills()


@router.post("/copilot", response_model=CopilotResponse)
def run_dispatch_copilot(
    payload: CopilotRequest,
    db: Annotated[Session, Depends(get_db)],
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> CopilotResponse:
    try:
        return agent.run_copilot(
            db,
            principal=principal,
            message=payload.message,
            preferred_skill=payload.skill,
        )
    except (ValueError, PermissionError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get("/hitl/pending", response_model=list[PendingActionRead])
def get_pending_hitl_actions(
    db: Annotated[Session, Depends(get_db)],
    _dispatcher: Annotated[Principal, Depends(require_roles(UserRole.DISPATCHER.value))],
    status_filter: str | None = Query(default="pending"),
) -> list[PendingActionRead]:
    return [
        PendingActionRead.model_validate(item)
        for item in tools.list_pending_actions(db, status_filter=status_filter)
    ]


@router.post("/hitl/{action_id}/decision", response_model=PendingActionRead)
def decide_hitl(
    action_id: str,
    payload: HitlDecisionRequest,
    db: Annotated[Session, Depends(get_db)],
    dispatcher: Annotated[Principal, Depends(require_roles(UserRole.DISPATCHER.value))],
) -> PendingActionRead:
    action = tools.decide_hitl_action(
        db,
        reviewer=dispatcher,
        action_id=action_id,
        approve=payload.approve,
        note=payload.note,
    )
    return PendingActionRead.model_validate(action)


@router.get("/audit", response_model=list[AuditLogRead])
def get_agent_audit_logs(
    db: Annotated[Session, Depends(get_db)],
    _dispatcher: Annotated[Principal, Depends(require_roles(UserRole.DISPATCHER.value))],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AuditLogRead]:
    return [AuditLogRead.model_validate(entry) for entry in tools.list_audit_logs(db, limit=limit)]
