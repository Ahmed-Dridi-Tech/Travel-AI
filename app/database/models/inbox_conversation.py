"""Inbox conversation: a case a person of the agency works on (assign, answer, escalate, resolve).

Not the same thing as `Conversation`, which is the AI chat thread of one session (its messages feed the assistant's memory and the customer's
history). An inbox conversation is created when an inquiry is recorded, and mirrors that chat's messages (`chat_conversation_id`) so the
agent sees the whole thread, next to what only the agency sees: internal notes and events."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import (
    Base,
    ChannelEnum,
    ConversationPriorityEnum,
    ConversationStatusEnum,
    TimestampMixin,
    UUIDMixin,
    pg_enum,
)


class InboxConversation(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "inbox_conversations"
    __table_args__ = (
        Index("ix_inbox_conversations_organization_id_status", "organization_id", "status"),
        Index("ix_inbox_conversations_organization_id_customer_phone", "organization_id", "customer_phone"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    channel: Mapped[ChannelEnum] = mapped_column(pg_enum(ChannelEnum, "inbox_channel"), default=ChannelEnum.CHAT, server_default=text("'chat'"))
    status: Mapped[ConversationStatusEnum] = mapped_column(
        pg_enum(ConversationStatusEnum, "inbox_conversation_status"), default=ConversationStatusEnum.OPEN, server_default=text("'open'")
    )
    priority: Mapped[ConversationPriorityEnum] = mapped_column(
        pg_enum(ConversationPriorityEnum, "inbox_conversation_priority"), default=ConversationPriorityEnum.NORMAL, server_default=text("'normal'")
    )
    inquiry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inquiries.id", ondelete="SET NULL", use_alter=True), index=True, default=None
    )
    chat_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), index=True, default=None
    )  # the AI chat thread this one mirrors
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True, default=None)
    assigned_to_team_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"), index=True, default=None)
    subject: Mapped[str | None] = mapped_column(String(200), default=None)
    customer_name: Mapped[str | None] = mapped_column(String(128), default=None)
    customer_phone: Mapped[str | None] = mapped_column(String(32), default=None)
    customer_email: Mapped[str | None] = mapped_column(String(255), default=None)
    first_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True, default=None)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    ai_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))  # a person has the case: the assistant stays quiet
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)  # stored; no alerting yet
    tags: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    extra: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, server_default=text("'{}'::jsonb"))
