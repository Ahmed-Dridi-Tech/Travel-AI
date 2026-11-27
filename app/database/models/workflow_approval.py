"""Workflow approval: the human decision a `human_approval` node waits for."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, UUIDMixin, utcnow


class WorkflowApproval(UUIDMixin, Base):
    __tablename__ = "workflow_approvals"

    execution_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_executions.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    step_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflow_steps.id", ondelete="CASCADE"), index=True)
    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("inquiries.id", ondelete="SET NULL"), default=None)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=text("now()"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    decision: Mapped[str | None] = mapped_column(String(16), default=None)  # approved | rejected
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    notes: Mapped[str | None] = mapped_column(Text, default=None)
    timeout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)  # after this the sweeper rejects it
