from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import events, presence
from app.ai import rag
from app.ai.hooks import run_post_hooks, run_pre_hooks
from app.ai.skills import resolve_skill_for_tool
from app.core.security import Principal
from app.models.delivery import (
    AgentAuditLog,
    ApprovalStatus,
    Delivery,
    DeliveryEvent,
    DeliveryStatus,
    HandoffOffer,
    HandoffStatus,
    PendingAction,
    User,
    UserRole,
)
from app.schemas.ai import HookEvent, ToolCallRecord
from app.services import delivery_service


class GetDeliveryTrackingArgs(BaseModel):
    delivery_id: str = Field(min_length=4, max_length=64)


class QueryDeliveryKnowledgeArgs(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    delivery_id: str | None = None
    limit: int = Field(default=3, ge=1, le=10)


class FindNearbyCouriersArgs(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_km: float = Field(default=5.0, gt=0, le=100)


class ListOpenHandoffsArgs(BaseModel):
    delivery_id: str | None = None
    limit: int = Field(default=10, ge=1, le=50)


class ReassignCourierArgs(BaseModel):
    delivery_id: str = Field(min_length=4, max_length=64)
    courier_id: str = Field(min_length=4, max_length=64)
    expected_version: int = Field(ge=1)
    reason: str = Field(default="dispatcher reassignment", min_length=2, max_length=300)


class CancelDeliveryArgs(BaseModel):
    delivery_id: str = Field(min_length=4, max_length=64)
    expected_version: int = Field(ge=1)
    reason: str = Field(default="dispatcher cancellation", min_length=2, max_length=300)


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Session, Principal, BaseModel], dict[str, Any]]
    read_only: bool = True


@dataclass
class ToolExecutionResult:
    tool_call: ToolCallRecord
    hooks: list[HookEvent]
    result: dict[str, Any]
    pending_action_id: str | None = None


def _handle_get_delivery_tracking(
    db: Session, principal: Principal, args: BaseModel
) -> dict[str, Any]:
    parsed = GetDeliveryTrackingArgs.model_validate(args)
    delivery = delivery_service.get_delivery(db, parsed.delivery_id)
    delivery_service.assert_access(delivery, principal)
    distance = rag.haversine_km(
        delivery.pickup_latitude,
        delivery.pickup_longitude,
        delivery.dropoff_latitude,
        delivery.dropoff_longitude,
    )
    timeline = list(
        db.scalars(
            select(DeliveryEvent)
            .where(DeliveryEvent.delivery_id == delivery.id)
            .order_by(DeliveryEvent.created_at)
        )
    )
    return {
        "delivery_id": delivery.id,
        "status": delivery.status,
        "courier_id": delivery.courier_id,
        "relay_count": delivery.relay_count,
        "version": delivery.version,
        "distance_km": distance,
        "estimated_eta_minutes": rag.estimate_eta_minutes(distance),
        "events": [ev.event_type for ev in timeline],
    }


def _handle_query_delivery_knowledge(
    db: Session, _principal: Principal, args: BaseModel
) -> dict[str, Any]:
    parsed = QueryDeliveryKnowledgeArgs.model_validate(args)
    res = rag.query_delivery_knowledge(
        db, query=parsed.query, delivery_id=parsed.delivery_id, limit=parsed.limit
    )
    return res.model_dump(mode="json")


def _handle_find_nearby_couriers(
    _db: Session, _principal: Principal, args: BaseModel
) -> dict[str, Any]:
    parsed = FindNearbyCouriersArgs.model_validate(args)
    matches = presence.nearby_couriers(parsed.latitude, parsed.longitude, parsed.radius_km)
    return {
        "count": len(matches),
        "couriers": [{"courier_id": cid, "distance_km": dist} for cid, dist in matches],
    }


def _handle_list_open_handoffs(
    db: Session, _principal: Principal, args: BaseModel
) -> dict[str, Any]:
    parsed = ListOpenHandoffsArgs.model_validate(args)
    stmt = (
        select(HandoffOffer)
        .where(HandoffOffer.status == HandoffStatus.OPEN.value)
        .order_by(HandoffOffer.created_at.desc())
        .limit(parsed.limit)
    )
    if parsed.delivery_id:
        stmt = stmt.where(HandoffOffer.delivery_id == parsed.delivery_id)
    offers = list(db.scalars(stmt))
    return {
        "count": len(offers),
        "handoffs": [
            {
                "id": offer.id,
                "delivery_id": offer.delivery_id,
                "from_courier_id": offer.from_courier_id,
                "reason": offer.reason,
                "expires_at": offer.expires_at.isoformat(),
            }
            for offer in offers
        ],
    }


def _handle_reassign_courier(db: Session, principal: Principal, args: BaseModel) -> dict[str, Any]:
    parsed = ReassignCourierArgs.model_validate(args)
    delivery = delivery_service.assign_courier(
        db,
        parsed.delivery_id,
        parsed.courier_id,
        parsed.expected_version,
        principal.user_id,
    )
    return {
        "delivery_id": delivery.id,
        "courier_id": delivery.courier_id,
        "status": delivery.status,
        "version": delivery.version,
    }


def _handle_cancel_delivery(db: Session, principal: Principal, args: BaseModel) -> dict[str, Any]:
    parsed = CancelDeliveryArgs.model_validate(args)
    delivery = delivery_service.update_status(
        db,
        parsed.delivery_id,
        DeliveryStatus.CANCELLED,
        parsed.expected_version,
        principal,
    )
    return {
        "delivery_id": delivery.id,
        "status": delivery.status,
        "version": delivery.version,
    }


TOOL_REGISTRY: dict[str, ToolDefinition] = {
    "get_delivery_tracking": ToolDefinition(
        name="get_delivery_tracking",
        description="Get live delivery status, Haversine distance/ETA, and event timeline.",
        args_model=GetDeliveryTrackingArgs,
        handler=_handle_get_delivery_tracking,
        read_only=True,
    ),
    "query_delivery_knowledge": ToolDefinition(
        name="query_delivery_knowledge",
        description="Run grounded RAG across dispatch policies and live delivery timelines.",
        args_model=QueryDeliveryKnowledgeArgs,
        handler=_handle_query_delivery_knowledge,
        read_only=True,
    ),
    "find_nearby_couriers": ToolDefinition(
        name="find_nearby_couriers",
        description="Query Redis GEO presence for nearest active couriers around coordinates.",
        args_model=FindNearbyCouriersArgs,
        handler=_handle_find_nearby_couriers,
        read_only=True,
    ),
    "list_open_handoffs": ToolDefinition(
        name="list_open_handoffs",
        description="List open relay handoff offers awaiting courier acceptance.",
        args_model=ListOpenHandoffsArgs,
        handler=_handle_list_open_handoffs,
        read_only=True,
    ),
    "reassign_delivery_courier": ToolDefinition(
        name="reassign_delivery_courier",
        description=("Assign or reassign a delivery courier; active reassignments pause for HITL."),
        args_model=ReassignCourierArgs,
        handler=_handle_reassign_courier,
        read_only=False,
    ),
    "cancel_delivery": ToolDefinition(
        name="cancel_delivery",
        description=(
            "Cancel a delivery; active picked-up/in-transit cancellations pause for HITL."
        ),
        args_model=CancelDeliveryArgs,
        handler=_handle_cancel_delivery,
        read_only=False,
    ),
}


def list_tool_schemas() -> list[dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": tool.args_model.model_json_schema(),
        }
        for tool in TOOL_REGISTRY.values()
    ]


def execute_tool(
    db: Session,
    *,
    principal: Principal,
    tool_name: str,
    raw_arguments: dict[str, Any],
    preferred_skill: str | None = None,
) -> ToolExecutionResult:
    started = perf_counter()
    tool = TOOL_REGISTRY.get(tool_name)
    if tool is None:
        raise ValueError(f"Unknown tool: {tool_name}")

    skill = resolve_skill_for_tool(tool_name, preferred_skill=preferred_skill)
    try:
        validated_args = tool.args_model.model_validate(raw_arguments)
    except ValidationError as exc:
        raise ValueError(f"Invalid arguments for '{tool_name}': {exc}") from exc

    arg_dict = validated_args.model_dump(mode="json")
    pre = run_pre_hooks(
        db,
        principal=principal,
        skill=skill,
        tool_name=tool_name,
        arguments=arg_dict,
    )
    if not pre.allowed:
        latency_ms = (perf_counter() - started) * 1000
        post_events = run_post_hooks(
            db,
            principal=principal,
            skill=skill,
            tool_name=tool_name,
            arguments=arg_dict,
            result={"blocked": True, "reason": pre.reason},
            allowed=False,
            reason=pre.reason,
            latency_ms=latency_ms,
        )
        return ToolExecutionResult(
            tool_call=ToolCallRecord(
                skill=skill.name,
                tool=tool_name,
                arguments=arg_dict,
                status="blocked",
                latency_ms=round(latency_ms, 3),
            ),
            hooks=[*pre.events, *post_events],
            result={"blocked": True, "reason": pre.reason},
        )

    if pre.override_result is not None and pre.pending_action_id is not None:
        latency_ms = (perf_counter() - started) * 1000
        post_events = run_post_hooks(
            db,
            principal=principal,
            skill=skill,
            tool_name=tool_name,
            arguments=arg_dict,
            result=pre.override_result,
            allowed=True,
            reason=pre.reason,
            latency_ms=latency_ms,
        )
        return ToolExecutionResult(
            tool_call=ToolCallRecord(
                skill=skill.name,
                tool=tool_name,
                arguments=arg_dict,
                status="pending_approval",
                latency_ms=round(latency_ms, 3),
            ),
            hooks=[*pre.events, *post_events],
            result=pre.override_result,
            pending_action_id=pre.pending_action_id,
        )

    output = tool.handler(db, principal, validated_args)
    latency_ms = (perf_counter() - started) * 1000
    post_events = run_post_hooks(
        db,
        principal=principal,
        skill=skill,
        tool_name=tool_name,
        arguments=arg_dict,
        result=output,
        allowed=True,
        reason="executed",
        latency_ms=latency_ms,
    )
    return ToolExecutionResult(
        tool_call=ToolCallRecord(
            skill=skill.name,
            tool=tool_name,
            arguments=arg_dict,
            status="executed",
            latency_ms=round(latency_ms, 3),
        ),
        hooks=[*pre.events, *post_events],
        result=output,
    )


def list_pending_actions(db: Session, status_filter: str | None = None) -> list[PendingAction]:
    stmt = select(PendingAction).order_by(PendingAction.created_at.desc())
    if status_filter:
        stmt = stmt.where(PendingAction.status == status_filter)
    return list(db.scalars(stmt))


def list_audit_logs(db: Session, limit: int = 50) -> list[AgentAuditLog]:
    return list(
        db.scalars(select(AgentAuditLog).order_by(AgentAuditLog.created_at.desc()).limit(limit))
    )


def decide_hitl_action(
    db: Session,
    *,
    reviewer: Principal,
    action_id: str,
    approve: bool,
    note: str = "",
) -> PendingAction:
    action = db.scalar(select(PendingAction).where(PendingAction.id == action_id).with_for_update())
    if action is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Pending action not found"
        )
    if action.status != ApprovalStatus.PENDING.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Action already '{action.status}'",
        )

    action.reviewed_by = reviewer.user_id
    action.review_note = note or ("approved" if approve else "rejected")
    action.reviewed_at = datetime.now(UTC)

    if approve:
        delivery = db.scalar(
            select(Delivery).where(Delivery.id == action.target_id).with_for_update()
        )
        if delivery is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Delivery not found")

        if action.action_type == "cancel_delivery":
            prev_status = delivery.status
            delivery.status = DeliveryStatus.CANCELLED.value
            delivery.version += 1
            delivery.updated_at = datetime.now(UTC)
            db.add(
                DeliveryEvent(
                    delivery_id=delivery.id,
                    event_type="delivery.cancelled.hitl",
                    actor_id=reviewer.user_id,
                    details={"from": prev_status, "note": action.review_note},
                )
            )
            events.enqueue(
                db,
                topic="delivery.status.changed",
                event_key=delivery.id,
                payload={"delivery_id": delivery.id, "status": delivery.status},
            )
        elif action.action_type == "reassign_delivery_courier":
            new_courier_id = str(action.payload["courier_id"])
            courier = db.get(User, new_courier_id)
            if courier is None or courier.role != UserRole.COURIER.value:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid courier"
                )
            old_courier_id = delivery.courier_id
            delivery.courier_id = new_courier_id
            if old_courier_id and old_courier_id != new_courier_id:
                delivery.relay_count += 1
            if delivery.status == DeliveryStatus.CREATED.value:
                delivery.status = DeliveryStatus.ASSIGNED.value
            delivery.version += 1
            delivery.updated_at = datetime.now(UTC)
            db.add(
                DeliveryEvent(
                    delivery_id=delivery.id,
                    event_type="delivery.reassigned.hitl",
                    actor_id=reviewer.user_id,
                    details={"from_courier_id": old_courier_id, "to_courier_id": new_courier_id},
                )
            )
            events.enqueue(
                db,
                topic="delivery.assigned",
                event_key=delivery.id,
                payload={"delivery_id": delivery.id, "courier_id": new_courier_id},
            )
        action.status = ApprovalStatus.APPROVED.value
    else:
        action.status = ApprovalStatus.REJECTED.value

    events.enqueue(
        db,
        topic="agent.hitl.decided",
        event_key=action.id,
        payload={
            "action_id": action.id,
            "status": action.status,
            "reviewed_by": reviewer.user_id,
        },
    )
    db.add(
        AgentAuditLog(
            actor_id=reviewer.user_id,
            skill_name="hitl-review",
            tool_name=action.action_type,
            hook_stage="hitl",
            allowed=approve,
            reason=f"HITL {action.status}: {action.review_note}",
            latency_ms=0.0,
            payload_summary={"action_id": action.id, "target_id": action.target_id},
        )
    )
    db.commit()
    db.refresh(action)
    events.publish_best_effort(db)
    return action
