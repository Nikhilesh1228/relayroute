from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class RagQueryRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    delivery_id: str | None = None
    limit: int = Field(default=3, ge=1, le=10)


class RagCitation(BaseModel):
    source_id: str
    source_type: Literal["delivery", "policy"]
    title: str
    snippet: str
    similarity_score: float
    matched_terms: list[str]


class RagQueryResponse(BaseModel):
    query: str
    grounded: bool
    answer: str
    citations: list[RagCitation]


class SkillSummary(BaseModel):
    name: str
    description: str
    allowed_roles: list[str]
    allowed_tools: list[str]
    hitl_tools: list[str]


class HookEvent(BaseModel):
    stage: str
    hook: str
    allowed: bool
    detail: str


class ToolCallRecord(BaseModel):
    skill: str
    tool: str
    arguments: dict[str, Any]
    status: Literal["executed", "pending_approval", "blocked"]
    latency_ms: float


class CopilotRequest(BaseModel):
    message: str = Field(min_length=2, max_length=1000)
    skill: str | None = None


class CopilotResponse(BaseModel):
    answer: str
    tool_call: ToolCallRecord
    hooks: list[HookEvent]
    result: dict[str, Any]
    pending_action_id: str | None = None


class PendingActionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    requested_by: str
    action_type: str
    target_id: str
    payload: dict[str, Any]
    reason: str
    risk_level: str
    status: str
    reviewed_by: str | None
    review_note: str | None
    created_at: datetime
    reviewed_at: datetime | None


class HitlDecisionRequest(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=500)


class AuditLogRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    actor_id: str
    skill_name: str
    tool_name: str
    hook_stage: str
    allowed: bool
    reason: str
    latency_ms: float
    payload_summary: dict[str, Any]
    created_at: datetime


class McpRequest(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: int | str | None = 1
    method: str = Field(min_length=1, max_length=120)
    params: dict[str, Any] = Field(default_factory=dict)


class McpError(BaseModel):
    code: int
    message: str


class McpResponse(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: int | str | None = None
    result: dict[str, Any] | None = None
    error: McpError | None = None


class EvalCaseResult(BaseModel):
    name: str
    category: str
    passed: bool
    latency_ms: float
    detail: str


class EvalReport(BaseModel):
    total_cases: int
    passed_cases: int
    tool_accuracy: float
    rag_groundedness: float
    hook_block_rate: float
    hitl_accuracy: float
    p95_latency_ms: float
    cases: list[EvalCaseResult]
