import re
from typing import Any

from sqlalchemy.orm import Session

from app.ai.hooks import contains_prompt_injection, run_post_hooks
from app.ai.skills import SKILLS
from app.ai.tools import execute_tool
from app.core.security import Principal
from app.schemas.ai import CopilotResponse, HookEvent, ToolCallRecord

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_COORD_RE = re.compile(r"(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)")
_VERSION_RE = re.compile(r"(?:version|v)\s*(\d+)", re.IGNORECASE)


def route_intent(message: str) -> tuple[str, dict[str, Any]]:
    lowered = message.lower()
    ids = _UUID_RE.findall(message)

    if any(word in lowered for word in ("reassign", "swap courier", "assign courier")) and (
        len(ids) >= 2
    ):
        version_match = _VERSION_RE.search(message)
        return "reassign_delivery_courier", {
            "delivery_id": ids[0],
            "courier_id": ids[1],
            "expected_version": int(version_match.group(1)) if version_match else 1,
            "reason": message[:250],
        }

    if "cancel" in lowered and ids:
        version_match = _VERSION_RE.search(message)
        return "cancel_delivery", {
            "delivery_id": ids[0],
            "expected_version": int(version_match.group(1)) if version_match else 1,
            "reason": message[:250],
        }

    if any(word in lowered for word in ("nearby courier", "nearest courier", "geo")) and (
        coord := _COORD_RE.search(message)
    ):
        return "find_nearby_couriers", {
            "latitude": float(coord.group(1)),
            "longitude": float(coord.group(2)),
            "radius_km": 5.0,
        }

    if any(word in lowered for word in ("handoff offer", "open handoff", "list handoff")):
        return "list_open_handoffs", {
            "delivery_id": ids[0] if ids else None,
            "limit": 10,
        }

    if any(word in lowered for word in ("track", "eta", "status", "where is")) and ids:
        return "get_delivery_tracking", {"delivery_id": ids[0]}

    return "query_delivery_knowledge", {
        "query": message,
        "delivery_id": ids[0] if ids else None,
        "limit": 3,
    }


def run_copilot(
    db: Session,
    *,
    principal: Principal,
    message: str,
    preferred_skill: str | None = None,
) -> CopilotResponse:
    if contains_prompt_injection(message):
        skill = SKILLS["delivery-tracking"]
        reason = "Blocked by prompt-injection security hook"
        hook_ev = HookEvent(
            stage="pre",
            hook="pii_and_injection_guard",
            allowed=False,
            detail=reason,
        )
        post = run_post_hooks(
            db,
            principal=principal,
            skill=skill,
            tool_name="copilot_router",
            arguments={"message": message},
            result={"blocked": True},
            allowed=False,
            reason=reason,
            latency_ms=0.1,
        )
        return CopilotResponse(
            answer=reason,
            tool_call=ToolCallRecord(
                skill=skill.name,
                tool="copilot_router",
                arguments={"message": "[REDACTED_INJECTION]"},
                status="blocked",
                latency_ms=0.1,
            ),
            hooks=[hook_ev, *post],
            result={"blocked": True, "reason": reason},
        )

    tool_name, args = route_intent(message)
    execution = execute_tool(
        db,
        principal=principal,
        tool_name=tool_name,
        raw_arguments=args,
        preferred_skill=preferred_skill,
    )

    if execution.tool_call.status == "blocked":
        answer = str(execution.result.get("reason", "Action blocked by policy hook."))
    elif execution.tool_call.status == "pending_approval":
        answer = (
            "Dispatch action queued for Human-in-the-Loop approval "
            f"(pending_action_id={execution.pending_action_id})."
        )
    elif tool_name == "query_delivery_knowledge":
        answer = str(execution.result.get("answer", "Retrieved grounded dispatch knowledge."))
    elif tool_name == "get_delivery_tracking":
        answer = (
            f"Delivery {execution.result['delivery_id']} is {execution.result['status']} "
            f"(ETA ~{execution.result['estimated_eta_minutes']} min)."
        )
    else:
        answer = f"Executed '{tool_name}' successfully."

    return CopilotResponse(
        answer=answer,
        tool_call=execution.tool_call,
        hooks=execution.hooks,
        result=execution.result,
        pending_action_id=execution.pending_action_id,
    )
