"""Agent, knowledge base and tool API schemas."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    industry: str = "travel"


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    description: str | None
    industry: str
    status: str
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    version_count: int = 0
    active_version: int | None = None  # number of the published version that is live, if any


class VersionCreate(BaseModel):
    instructions: str = Field(min_length=1)
    greeting: str | None = None
    language_config: dict[str, Any] = Field(default_factory=dict)
    tool_config: dict[str, Any] = Field(default_factory=dict)
    memory_config: dict[str, Any] = Field(default_factory=dict)
    knowledge_base_ids: list[uuid.UUID] = Field(default_factory=list)
    industry_pack: str | None = Field(default=None, max_length=32, description="hospitality | healthcare | none: its tools, prompt and language apply")


class VersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent_id: uuid.UUID
    organization_id: uuid.UUID
    version_number: int
    instructions: str
    greeting: str | None
    language_config: dict[str, Any]
    tool_config: dict[str, Any]
    memory_config: dict[str, Any]
    knowledge_base_ids: list[Any]
    industry_pack: str | None = None
    effective_tools: list[str] = Field(default_factory=list)  # what the agent can really use: the pack's tools merged in (every tool when none is set)
    published_at: datetime | None
    published_by: uuid.UUID | None
    evaluation_score: float | None
    created_at: datetime
    is_published: bool


class ToolOut(BaseModel):
    name: str
    description: str
    intent_triggers: list[str]
    input_schema: dict[str, str]
    side_effect: str
    requires_auth: bool
    timeout_seconds: int


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


class KnowledgeBaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    description: str | None
    status: str
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    knowledge_base_id: uuid.UUID
    organization_id: uuid.UUID
    filename: str
    file_type: str
    file_size_bytes: int
    status: str
    error_message: str | None
    chunk_count: int
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
