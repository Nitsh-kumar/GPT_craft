from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Optional, List
from datetime import datetime
from uuid import UUID


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=16000)
    conversation_id: Optional[int] = None
    model: Optional[str] = None
    mode: Optional[str] = "standard"
    request_id: Optional[UUID] = None


class ChatResponse(BaseModel):
    response: str
    tokens_used: int
    tokens_remaining: int
    conversation_id: int
    usage_estimated: bool = False
    model_used: Optional[str] = None
    mode_used: Optional[str] = "standard"


class ActionResponse(BaseModel):
    """An action the user decided about, and what is known about its result."""
    action_id: str
    tool_call_id: Optional[str] = None
    tool: str
    tier: int
    parameters: dict
    status: Literal["running", "completed", "failed", "rejected", "stopped", "not_run", "unknown"]
    output: Optional[str] = None


class MessageResponse(BaseModel):
    id: int
    role: str
    content: str
    created_at: datetime
    model_used: Optional[str] = None
    mode_used: Optional[str] = None
    # On a user message: the decided actions of the turn it started.
    actions: List[ActionResponse] = []

    model_config = ConfigDict(from_attributes=True)


class ConversationResponse(BaseModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class QuotaResponse(BaseModel):
    requestsRemaining: int
    tokensRemaining: int
    totalRequests: int
    totalTokens: int


class ModelInfoResponse(BaseModel):
    id: str
    name: str
    description: str
    requiredPlan: str


class ApprovalDecisionRequest(BaseModel):
    actionId: str
    decision: Literal["approve", "modify", "reject"]
    modifiedParams: Optional[dict] = None
    feedback: Optional[str] = None


class ApprovalPendingResponse(BaseModel):
    actionId: str
    conversationId: int
    tool: str
    toolName: Optional[str] = None
    tier: int
    parameters: dict
    rationale: str
    diff: Optional[str] = None
    status: str
