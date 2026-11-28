"""Request and response shapes of the workflow routes."""

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TRIGGER_TYPES = ("inquiry_created", "inquiry_approved", "manual", "conversation_ended", "webhook")
EXECUTION_STATUSES = ("running", "waiting_human", "completed", "failed", "cancelled")


class DefinitionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    trigger_type: Literal["inquiry_created", "inquiry_approved", "manual", "conversation_ended", "webhook"]
    definition: dict[str, Any] = Field(description="The graph: see app/services/workflow_graph.py for the two accepted shapes")
    status: Literal["draft", "active"] = Field(default="active", description="`draft` saves without making it live (publish makes it live)")

    @field_validator("name")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be empty")
        return value


class DefinitionUpdate(BaseModel):
    """What the visual builder saves: the whole workflow (the same fields as a new one, without a status)."""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    trigger_type: Literal["inquiry_created", "inquiry_approved", "manual", "conversation_ended", "webhook"]
    definition: dict[str, Any]

    @field_validator("name")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be empty")
        return value


class DefinitionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    trigger_type: str
    version: int
    status: str
    definition: dict[str, Any]
    created_at: datetime


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    node_id: str
    node_type: str
    status: str
    input_data: dict[str, Any]
    output_data: dict[str, Any]
    error_message: str | None
    attempt_count: int
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None = None  # completed_at - started_at
    created_at: datetime


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    execution_id: uuid.UUID
    step_id: uuid.UUID
    inquiry_id: uuid.UUID | None
    requested_at: datetime
    decided_at: datetime | None
    decision: str | None
    decided_by: uuid.UUID | None
    notes: str | None
    timeout_at: datetime | None


class InquirySummary(BaseModel):
    """What the person approving needs to see, from the inquiry the approval is about."""

    id: uuid.UUID
    inquiry_type: str
    status: str
    destination: str | None
    departure_date: date | None
    return_date: date | None
    travelers: int | None
    customer_name: str | None
    customer_phone: str | None
    callback_time: str | None
    agent_summary: str | None
    agent_recommendation: str | None
    raw_message: str
    created_at: datetime


class PendingApprovalOut(ApprovalOut):
    workflow_name: str
    node_id: str
    inquiry: InquirySummary | None


class ExecutionOut(BaseModel):
    id: uuid.UUID
    workflow_definition_id: uuid.UUID
    workflow_name: str
    inquiry_id: uuid.UUID | None
    status: str
    current_node_id: str | None
    step_count: int
    error_message: str | None
    attempt_count: int
    started_at: datetime
    completed_at: datetime | None


class ExecutionDetail(ExecutionOut):
    trigger_payload: dict[str, Any]
    context: dict[str, Any]
    steps: list[StepOut]
    approvals: list[ApprovalOut]
    pending_approval: PendingApprovalOut | None = None


class DecideRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("notes")
    @classmethod
    def _trim(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None
