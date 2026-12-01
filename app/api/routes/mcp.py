from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.ai.mcp_server import handle_mcp_request
from app.core.security import Principal, get_current_principal
from app.db.session import get_db
from app.schemas.ai import McpRequest, McpResponse

router = APIRouter(prefix="/mcp", tags=["mcp"])


@router.post("", response_model=McpResponse)
def mcp_rpc_endpoint(
    payload: McpRequest,
    db: Annotated[Session, Depends(get_db)],
    principal: Annotated[Principal, Depends(get_current_principal)],
) -> McpResponse:
    return handle_mcp_request(db, principal=principal, rpc=payload)
