"""Workflow step: what happened at one node of an execution. Written as `running` BEFORE the node's handler is called."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, CreatedAtMixin, UUIDMixin


class WorkflowStep(UUIDMixin, CreatedAtMixin, Base):
    __tablename__ = "workflow_steps"

    execution_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_executions.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    node_id: Mapped[str] = mapped_column(String(64))  # the node of the definition
    node_type: Mapped[str] = mapped_column(String(24))  # trigger | condition | action | human_approval | delay | end
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default=text("'pending'"))  # pending | running | completed | failed | skipped
    input_data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    output_data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    error_message: Mapped[str | None] = mapped_column(Text, default=None)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
