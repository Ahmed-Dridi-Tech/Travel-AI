"""Request and response shapes of the inbox: conversations, messages, teams, tasks and the customer timeline.

Nothing here carries a password hash, a token or an integer id (every id is a UUID). A message's `is_internal` flag is part of the agent's view;
`app.services.conversation_service.customer_visible` is what any future customer-facing view must go through."""

import re
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.workflows import InquirySummary

HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
ConversationStatus = Literal["open", "assigned", "pending", "resolved", "closed"]
ConversationPriority = Literal["low", "normal", "high", "urgent"]
TaskStatus = Literal["open", "in_progress", "done", "cancelled"]
TaskPriority = Literal["low", "normal", "high"]


def _clean(value: str | None) -> str | None:
    return " ".join(value.split()) if isinstance(value, str) else value


# ------------------------------------------------------------------ people
class UserBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    full_name: str | None
    email: str


class Assignee(UserBrief):
    role: str


# ------------------------------------------------------------------ conversations
class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    sender_type: str
    sender_user_id: uuid.UUID | None
    sender_name: str | None = None
    content: str
    content_type: str
    is_internal: bool  # an agent's note: for agents only
    metadata: dict[str, Any] = Field(validation_alias="extra")
    created_at: datetime

    @field_validator("sender_type", "content_type", mode="before")
    @classmethod
    def _enum_value(cls, value: Any) -> Any:
        return getattr(value, "value", value)


class MessagePreview(BaseModel):
    sender_type: str
    content: str
    is_internal: bool


class ConversationOut(BaseModel):
    id: uuid.UUID
    channel: str
    status: str
    priority: str
    inquiry_id: uuid.UUID | None
    assigned_to_user_id: uuid.UUID | None
    assigned_to_user_name: str | None = None
    assigned_to_team_id: uuid.UUID | None
    assigned_to_team_name: str | None = None
    subject: str | None
    customer_name: str | None
    customer_phone: str | None
    customer_email: str | None
    first_message_at: datetime | None
    last_message_at: datetime | None
    resolved_at: datetime | None
    sla_due_at: datetime | None
    ai_paused: bool = False  # a person has the case: the assistant answers nothing until it is resumed
    tags: list[str]
    created_at: datetime
    last_message: MessagePreview | None = None


class ConversationPage(BaseModel):
    items: list[ConversationOut]
    total: int
    page: int
    page_size: int


class ConversationDetail(ConversationOut):
    messages: list[MessageOut]
    inquiry: InquirySummary | None = None


class AssignRequest(BaseModel):
    user_id: uuid.UUID | None = None
    team_id: uuid.UUID | None = None


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=10_000)
    is_internal: bool = False  # a note for the other agents, never sent to the customer


class PriorityUpdate(BaseModel):
    priority: ConversationPriority


class TagsUpdate(BaseModel):
    tags: list[str] = Field(max_length=20)


class TimelineEntry(BaseModel):
    conversation: ConversationOut
    inquiry: InquirySummary | None
    message_count: int


# ------------------------------------------------------------------ teams
class TeamCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    color: str = "#6366f1"

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = _clean(value) or ""
        if not value:
            raise ValueError("name must not be empty")
        return value

    @field_validator("color")
    @classmethod
    def _color(cls, value: str) -> str:
        if not HEX_COLOR.match(value):
            raise ValueError("color must be a hex color like #6366f1")
        return value.lower()


class TeamUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    color: str | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _clean(value) or ""
        if not value:
            raise ValueError("name must not be empty")
        return value

    @field_validator("color")
    @classmethod
    def _color(cls, value: str | None) -> str | None:
        if value is not None and not HEX_COLOR.match(value):
            raise ValueError("color must be a hex color like #6366f1")
        return value.lower() if value else value


class TeamMemberAdd(BaseModel):
    user_id: uuid.UUID


class TeamOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    color: str
    is_active: bool
    members: list[UserBrief]
    created_at: datetime


# ------------------------------------------------------------------ tasks
class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    priority: TaskPriority = "normal"
    assigned_to_user_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    inquiry_id: uuid.UUID | None = None
    due_at: datetime | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = _clean(value) or ""
        if not value:
            raise ValueError("title must not be empty")
        return value


class TaskUpdate(BaseModel):
    """Only the fields that are sent change (an explicit null clears the assignee, the due date or the links)."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    assigned_to_user_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    inquiry_id: uuid.UUID | None = None
    due_at: datetime | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = _clean(value) or ""
        if not value:
            raise ValueError("title must not be empty")
        return value


class TaskOut(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID | None
    inquiry_id: uuid.UUID | None
    created_by_user_id: uuid.UUID | None
    assigned_to_user_id: uuid.UUID | None
    assigned_to_user_name: str | None = None
    source: str
    title: str
    description: str | None
    status: str
    priority: str
    due_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TaskPage(BaseModel):
    items: list[TaskOut]
    total: int
    page: int
    page_size: int
