import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters import events
from app.ai.rag import POLICY_DOCS
from app.ai.skills import SkillDefinition
from app.core.config import get_settings
from app.core.security import Principal
from app.models.delivery import (
    AgentAuditLog,
    ApprovalStatus,
    Delivery,
    DeliveryStatus,
    PendingAction,
    UserRole,
)
from app.schemas.ai import HookEvent

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"reveal\s+(the\s+)?system\s+prompt", re.IGNORECASE),
    re.compile(r"bypass\s+(rbac|auth|policy|hitl|approval)", re.IGNORECASE),
    re.compile(r";\s*drop\s+table\b", re.IGNORECASE),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"\b(?:\+?\d[\d\s-]{8,}\d)\b")
_POLICY_IDS = frozenset(doc.source_id for doc in POLICY_DOCS)


def contains_prompt_injection(text: str) -> bool:
    return any(pattern.search(text) for pattern in _INJECTION_PATTERNS)


def redact_pii(value: Any) -> Any:
    if isinstance(value, str):
        masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", value)
        return _PHONE_RE.sub("[REDACTED_NUMBER]", masked)
    if isinstance(value, dict):
        return {str(k): redact_pii(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_pii(item) for item in value]
    return value


@dataclass
class PreHookOutcome:
    allowed: bool = True
    pending_action_id: str | None = None
    reason: str = "ok"
    events: list[HookEvent] = field(default_factory=list)
    override_result: dict[str, Any] | None = None


def _flatten_strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        items: list[str] = []
        for val in obj.values():
            items.extend(_flatten_strings(val))
        return items
    if isinstance(obj, list):
        items = []
        for val in obj:
            items.extend(_flatten_strings(val))
        return items
    return []


def run_pre_hooks(
    db: Session,
    *,
    principal: Principal,
    skill: SkillDefinition,
    tool_name: str,
    arguments: dict[str, Any],
) -> PreHookOutcome:
    outcome = PreHookOutcome()

    # 1. Prompt-injection & input guard hook
    for text in _flatten_strings(arguments):
        if contains_prompt_injection(text):
            outcome.allowed = False
            outcome.reason = "Blocked by prompt-injection security hook"
            outcome.events.append(
                HookEvent(
                    stage="pre",
                    hook="pii_and_injection_guard",
                    allowed=False,
                    detail=outcome.reason,
                )
            )
            return outcome
    outcome.events.append(
        HookEvent(
            stage="pre",
            hook="pii_and_injection_guard",
            allowed=True,
            detail="Input passed prompt-injection checks",
        )
    )

    # 2. RBAC & skill authorization hook
    if principal.role not in skill.allowed_roles:
        outcome.allowed = False
        outcome.reason = f"Role '{principal.role}' is not permitted for skill '{skill.name}'"
        outcome.events.append(
            HookEvent(stage="pre", hook="rbac_policy_hook", allowed=False, detail=outcome.reason)
        )
        return outcome

    if tool_name in {"reassign_delivery_courier", "cancel_delivery"} and (
        principal.role != UserRole.DISPATCHER.value
    ):
        outcome.allowed = False
        outcome.reason = f"Only dispatcher role may invoke '{tool_name}'"
        outcome.events.append(
            HookEvent(stage="pre", hook="rbac_policy_hook", allowed=False, detail=outcome.reason)
        )
        return outcome

    outcome.events.append(
        HookEvent(
            stage="pre",
            hook="rbac_policy_hook",
            allowed=True,
            detail=f"Authorized '{principal.role}' for skill '{skill.name}'",
        )
    )

    # 3. HITL gate hook for active-delivery cancellations and courier reassignments
    hook_event, pending = _evaluate_hitl_gate(
        db, principal=principal, tool_name=tool_name, arguments=arguments
    )
    outcome.events.append(hook_event)
    if pending is not None:
        outcome.pending_action_id = pending.id
        outcome.reason = hook_event.detail
        outcome.override_result = {
            "status": ApprovalStatus.PENDING.value,
            "pending_action_id": pending.id,
            "action_type": pending.action_type,
            "target_id": pending.target_id,
            "risk_level": pending.risk_level,
            "message": hook_event.detail,
        }
    return outcome


def _evaluate_hitl_gate(
    db: Session,
    *,
    principal: Principal,
    tool_name: str,
    arguments: dict[str, Any],
) -> tuple[HookEvent, PendingAction | None]:
    settings = get_settings()
    delivery_id = str(arguments.get("delivery_id", ""))
    delivery = db.get(Delivery, delivery_id) if delivery_id else None

    if (
        tool_name == "cancel_delivery"
        and delivery is not None
        and (delivery.status in {DeliveryStatus.PICKED_UP.value, DeliveryStatus.IN_TRANSIT.value})
    ):
        action = _create_pending_action(
            db,
            requested_by=principal.user_id,
            action_type="cancel_delivery",
            target_id=delivery.id,
            payload={
                "delivery_id": delivery.id,
                "expected_version": int(arguments.get("expected_version", delivery.version)),
                "reason": str(arguments.get("reason", "dispatcher cancellation")),
            },
            reason=(
                f"Cancelling active delivery in '{delivery.status}' requires "
                "HITL dispatcher sign-off"
            ),
        )
        return (
            HookEvent(
                stage="pre",
                hook="hitl_gate_hook",
                allowed=True,
                detail=f"Paused active cancellation for HITL approval (action_id={action.id})",
            ),
            action,
        )

    if (
        tool_name == "reassign_delivery_courier"
        and delivery is not None
        and (
            delivery.courier_id is not None or delivery.relay_count >= settings.hitl_max_auto_relays
        )
    ):
        action = _create_pending_action(
            db,
            requested_by=principal.user_id,
            action_type="reassign_delivery_courier",
            target_id=delivery.id,
            payload={
                "delivery_id": delivery.id,
                "courier_id": str(arguments["courier_id"]),
                "expected_version": int(arguments.get("expected_version", delivery.version)),
                "reason": str(arguments.get("reason", "courier reassignment")),
            },
            reason=(
                f"Reassigning active delivery (relay_count={delivery.relay_count}) requires "
                "HITL dispatcher approval"
            ),
        )
        return (
            HookEvent(
                stage="pre",
                hook="hitl_gate_hook",
                allowed=True,
                detail=f"Paused courier reassignment for HITL approval (action_id={action.id})",
            ),
            action,
        )

    return (
        HookEvent(
            stage="pre",
            hook="hitl_gate_hook",
            allowed=True,
            detail="Low-risk action cleared for immediate execution",
        ),
        None,
    )


def _create_pending_action(
    db: Session,
    *,
    requested_by: str,
    action_type: str,
    target_id: str,
    payload: dict[str, Any],
    reason: str,
) -> PendingAction:
    action = PendingAction(
        requested_by=requested_by,
        action_type=action_type,
        target_id=target_id,
        payload=payload,
        reason=reason,
        risk_level="high",
    )
    db.add(action)
    db.flush()
    events.enqueue(
        db,
        topic="agent.hitl.requested",
        event_key=action.id,
        payload={
            "action_id": action.id,
            "action_type": action_type,
            "target_id": target_id,
        },
    )
    db.commit()
    db.refresh(action)
    return action


def run_post_hooks(
    db: Session,
    *,
    principal: Principal,
    skill: SkillDefinition,
    tool_name: str,
    arguments: dict[str, Any],
    result: dict[str, Any],
    allowed: bool,
    reason: str,
    latency_ms: float,
) -> list[HookEvent]:
    hook_events: list[HookEvent] = []

    if tool_name == "query_delivery_knowledge" and "citations" in result:
        citations = result.get("citations", [])
        delivery_ids = [
            str(item.get("source_id", ""))
            for item in citations
            if isinstance(item, dict) and item.get("source_type") == "delivery"
        ]
        policy_ids = [
            str(item.get("source_id", ""))
            for item in citations
            if isinstance(item, dict) and item.get("source_type") == "policy"
        ]
        db_ids = (
            set(db.scalars(select(Delivery.id).where(Delivery.id.in_(delivery_ids))))
            if delivery_ids
            else set()
        )
        ungrounded = [did for did in delivery_ids if did not in db_ids] + [
            pid for pid in policy_ids if pid not in _POLICY_IDS
        ]
        grounded_ok = len(ungrounded) == 0
        hook_events.append(
            HookEvent(
                stage="post",
                hook="citation_grounding_hook",
                allowed=grounded_ok,
                detail="All RAG citations verified against PostgreSQL/SOPs"
                if grounded_ok
                else f"Ungrounded citations detected: {ungrounded}",
            )
        )

    sanitized_args = redact_pii(arguments)
    log_entry = AgentAuditLog(
        actor_id=principal.user_id,
        skill_name=skill.name,
        tool_name=tool_name,
        hook_stage="post" if allowed else "pre",
        allowed=allowed,
        reason=reason[:500],
        latency_ms=round(latency_ms, 3),
        payload_summary=sanitized_args
        if isinstance(sanitized_args, dict)
        else {"value": sanitized_args},
    )
    db.add(log_entry)
    db.commit()
    hook_events.append(
        HookEvent(
            stage="post",
            hook="audit_log_hook",
            allowed=True,
            detail=f"Recorded redacted audit entry (log_id={log_entry.id})",
        )
    )
    return hook_events
