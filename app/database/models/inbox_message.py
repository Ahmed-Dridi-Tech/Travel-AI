"""Inbox message: one line of an inbox conversation (customer, agent, AI, or a system event), possibly an internal note."""

import uuid
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, ContentTypeEnum, CreatedAtMixin, SenderTypeEnum, UUIDMixin, pg_enum


class InboxMessage(UUIDMixin, CreatedAtMixin, Base):
    """`is_internal`: an agent's note, never shown to the customer (and, with `system` events, never part of the customer's history).
    `source_message_id`: the chat `Message` this line mirrors, so mirroring the same chat twice adds nothing."""

    __tablename__ = "inbox_messages"
    __table_args__ = (
        Index("ix_inbox_messages_conversation_id_created_at", "conversation_id", "created_at"),
        Index(
            "uq_inbox_messages_conversation_id_source_message_id", "conversation_id", "source_message_id",
            unique=True, postgresql_where=text("source_message_id IS NOT NULL"),
        ),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inbox_conversations.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    sender_type: Mapped[SenderTypeEnum] = mapped_column(pg_enum(SenderTypeEnum, "inbox_sender_type"))
    sender_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    content: Mapped[str] = mapped_column(Text)
    content_type: Mapped[ContentTypeEnum] = mapped_column(pg_enum(ContentTypeEnum, "inbox_content_type"), default=ContentTypeEnum.TEXT, server_default=text("'text'"))
    extra: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, server_default=text("'{}'::jsonb"))
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    source_message_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), default=None)
