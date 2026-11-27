"""Workflow execution: one run of a definition, persisted so it survives a crash and can be resumed."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, CreatedAtMixin, UUIDMixin, utcnow


class WorkflowExecution(UUIDMixin, CreatedAtMixin, Base):
    """status: running | waiting_human | completed | failed | cancelled.

    `next_retry_at` doubles as the lease of a running execution (a worker that dies leaves it to expire), the wake-up time of a
    delay node and the time of the next retry after a failure: the sweeper resumes every `running` execution whose time has come."""

    __tablename__ = "workflow_executions"
    __table_args__ = (
        Index("ix_workflow_executions_organization_id_status", "organization_id", "status"),
        Index("uq_workflow_executions_idempotency_key", "idempotency_key", unique=True, postgresql_where=text("idempotency_key IS NOT NULL")),
    )

    workflow_definition_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_definitions.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("inquiries.id", ondelete="SET NULL"), index=True, default=None)
    trigger_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(16), default="running", server_default=text("'running'"))
    current_node_id: Mapped[str | None] = mapped_column(String(64), default=None)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    error_message: Mapped[str | None] = mapped_column(Text, default=None)
    attempt_count: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    idempotency_key: Mapped[str | None] = mapped_column(String(255), default=None)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=text("now()"))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
