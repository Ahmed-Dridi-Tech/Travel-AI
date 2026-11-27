"""Task: a piece of work for a person of the agency ("call the customer back"), optionally tied to a conversation or an inquiry."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, TaskPriorityEnum, TaskStatusEnum, TimestampMixin, UUIDMixin, pg_enum


class Task(UUIDMixin, TimestampMixin, Base):
    """`created_by_user_id` is empty for a task a workflow created (`source` = "workflow", `workflow_execution_id` says which run)."""

    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_organization_id_status", "organization_id", "status"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("inbox_conversations.id", ondelete="SET NULL"), index=True, default=None)
    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("inquiries.id", ondelete="SET NULL"), index=True, default=None)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True, default=None)
    workflow_execution_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_executions.id", ondelete="SET NULL"), default=None)
    source: Mapped[str] = mapped_column(String(16), default="user", server_default=text("'user'"))  # user | workflow
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[TaskStatusEnum] = mapped_column(pg_enum(TaskStatusEnum, "task_status"), default=TaskStatusEnum.OPEN, server_default=text("'open'"))
    priority: Mapped[TaskPriorityEnum] = mapped_column(pg_enum(TaskPriorityEnum, "task_priority"), default=TaskPriorityEnum.NORMAL, server_default=text("'normal'"))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
