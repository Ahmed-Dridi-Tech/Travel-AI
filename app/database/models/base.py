"""Declarative base, shared column mixins and enum types."""

import enum
import threading
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import DateTime, ForeignKey, MetaData, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.constants import DEMO_ORG_ID

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Declarative base. Explicit constraint names keep Alembic migrations deterministic."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


_clock_lock = threading.Lock()
_last_timestamp = datetime.min.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    """Timezone-aware UTC now, strictly increasing within the process.

    The Windows clock ticks every ~15 ms, so rapid inserts would share a created_at and chat
    messages would sort ambiguously. Bumping by 1 microsecond keeps insertion order exact.
    """
    global _last_timestamp
    with _clock_lock:
        now = datetime.now(timezone.utc)
        if now <= _last_timestamp:
            now = _last_timestamp + timedelta(microseconds=1)
        _last_timestamp = now
        return now


class UUIDMixin:
    """UUID primary key generated client-side with uuid4."""

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class CreatedAtMixin:
    """created_at set automatically on insert."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now(), nullable=False
    )


class TimestampMixin(CreatedAtMixin):
    """created_at on insert, updated_at on insert and every update."""

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )


class OrgOwnedMixin:
    """The tenant that owns the row. Every query on such a table filters on it (see the repositories).

    The Python-side default is the demo organization, so code that does not know about tenants yet (and the seed data
    that predates them) keeps working; the application passes the real organization explicitly."""

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id"), index=True, default=DEMO_ORG_ID, nullable=False
    )


class RoleEnum(str, enum.Enum):
    """Author of a chat message."""

    USER = "user"
    ASSISTANT = "assistant"


class InquiryTypeEnum(str, enum.Enum):
    """Kind of request forwarded to the travel agency."""

    FLIGHT = "flight"
    HOTEL = "hotel"
    PACKAGE = "package"
    OTHER = "other"
    APPOINTMENT = "appointment"  # a medical appointment request (healthcare pack)


class InquiryStatusEnum(str, enum.Enum):
    """Agency-side handling status of an inquiry."""

    PENDING = "pending"
    HANDLED = "handled"
    CLOSED = "closed"
    PENDING_APPROVAL = "pending_approval"  # the agent collected the details; a human must confirm
    APPROVED = "approved"  # a human confirmed
    REJECTED = "rejected"  # a human declined


class ChannelEnum(str, enum.Enum):
    """Where an inbox conversation comes from."""

    CHAT = "chat"
    WHATSAPP = "whatsapp"
    VOICE = "voice"
    EMAIL = "email"


class ConversationStatusEnum(str, enum.Enum):
    """Where an inbox conversation stands: open (nobody has it), assigned, pending (waiting for the customer), resolved, closed."""

    OPEN = "open"
    ASSIGNED = "assigned"
    PENDING = "pending"
    RESOLVED = "resolved"
    CLOSED = "closed"


class ConversationPriorityEnum(str, enum.Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class SenderTypeEnum(str, enum.Enum):
    """Who wrote an inbox message. `system` messages are events (assigned, resolved...) and, like internal notes, are never shown to a customer."""

    CUSTOMER = "customer"
    AGENT = "agent"
    AI = "ai"
    SYSTEM = "system"


class ContentTypeEnum(str, enum.Enum):
    TEXT = "text"
    IMAGE = "image"
    FILE = "file"
    EVENT = "event"


class TaskStatusEnum(str, enum.Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"


class TaskPriorityEnum(str, enum.Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


def pg_enum(enum_cls: type[enum.Enum], name: str) -> SAEnum:
    """Native PostgreSQL enum persisting the member *values* ('user'), not names ('USER')."""
    return SAEnum(enum_cls, name=name, values_callable=lambda e: [m.value for m in e])
