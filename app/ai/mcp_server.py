import json
import sys
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import __version__
from app.ai.skills import list_skills
from app.ai.tools import execute_tool, list_tool_schemas
from app.core.security import Principal
from app.db.session import SessionLocal
from app.models.delivery import Delivery
from app.schemas.ai import McpError, McpRequest, McpResponse


def handle_mcp_request(
    db: Session,
    *,
    principal: Principal,
    rpc: McpRequest,
) -> McpResponse:
    method = rpc.method

    if method == "initialize":
        return McpResponse(
            id=rpc.id,
            result={
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "relayroute-mcp", "version": __version__},
            },
        )

    if method == "tools/list":
        return McpResponse(id=rpc.id, result={"tools": list_tool_schemas()})

    if method == "resources/list":
        return McpResponse(
            id=rpc.id,
            result={
                "resources": [
                    {
                        "uri": "relayroute://skills",
                        "name": "RelayRoute Dispatch Skills",
                        "mimeType": "application/json",
                    },
                    {
                        "uri": "relayroute://deliveries/summary",
                        "name": "Active Delivery Summary",
                        "mimeType": "application/json",
                    },
                ]
            },
        )

    if method == "resources/read":
        uri = str(rpc.params.get("uri", ""))
        if uri == "relayroute://skills":
            payload: dict[str, Any] = {"skills": [skill.model_dump() for skill in list_skills()]}
        elif uri == "relayroute://deliveries/summary":
            total_deliveries = int(db.scalar(select(func.count()).select_from(Delivery)) or 0)
            payload = {"total_deliveries": total_deliveries}
        else:
            return McpResponse(
                id=rpc.id,
                error=McpError(code=-32602, message=f"Unknown resource URI: {uri}"),
            )
        return McpResponse(
            id=rpc.id,
            result={
                "contents": [
                    {"uri": uri, "mimeType": "application/json", "text": json.dumps(payload)}
                ]
            },
        )

    if method == "tools/call":
        tool_name = str(rpc.params.get("name", ""))
        raw_args = rpc.params.get("arguments", {})
        if not isinstance(raw_args, dict):
            return McpResponse(
                id=rpc.id,
                error=McpError(code=-32602, message="Tool arguments must be a JSON object"),
            )
        preferred_skill = rpc.params.get("skill")
        skill_hint = str(preferred_skill) if isinstance(preferred_skill, str) else None
        try:
            execution = execute_tool(
                db,
                principal=principal,
                tool_name=tool_name,
                raw_arguments=raw_args,
                preferred_skill=skill_hint,
            )
        except (ValueError, PermissionError) as exc:
            return McpResponse(id=rpc.id, error=McpError(code=-32602, message=str(exc)))
        except HTTPException as exc:
            return McpResponse(id=rpc.id, error=McpError(code=-32000, message=str(exc.detail)))

        return McpResponse(
            id=rpc.id,
            result={
                "isError": execution.tool_call.status == "blocked",
                "status": execution.tool_call.status,
                "skill": execution.tool_call.skill,
                "pending_action_id": execution.pending_action_id,
                "hooks": [hook.model_dump() for hook in execution.hooks],
                "content": [{"type": "text", "text": json.dumps(execution.result, default=str)}],
                "structuredContent": execution.result,
            },
        )

    return McpResponse(
        id=rpc.id,
        error=McpError(code=-32601, message=f"Method not found: {method}"),
    )


def run_stdio_server() -> None:  # pragma: no cover
    principal = Principal(user_id="mcp-local", email="mcp@local", role="dispatcher")
    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            rpc = McpRequest.model_validate_json(text)
            with SessionLocal() as db:
                response = handle_mcp_request(db, principal=principal, rpc=rpc)
        except Exception as exc:
            response = McpResponse(id=None, error=McpError(code=-32700, message=str(exc)))
        sys.stdout.write(response.model_dump_json() + "\n")
        sys.stdout.flush()
