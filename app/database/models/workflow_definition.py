"""Workflow definition: a versioned graph (nodes and edges) that runs when its trigger happens."""

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, TimestampMixin, UUIDMixin


class WorkflowDefinition(UUIDMixin, TimestampMixin, Base):
    """trigger_type: conversation_ended | inquiry_created | manual | webhook. Only an `active` definition is triggered."""

    __tablename__ = "workflow_definitions"
    __table_args__ = (Index("ix_workflow_definitions_organization_id_trigger_type_status", "organization_id", "trigger_type", "status"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text, default=None)
    trigger_type: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)  # {"nodes": [...]}
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default=text("'draft'"))  # draft | active | archived
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
