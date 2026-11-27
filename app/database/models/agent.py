"""Agent model: a configurable assistant of one organization. Its behaviour lives in immutable versions (agent_version.py)."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import Base, TimestampMixin, UUIDMixin

if TYPE_CHECKING:
    from app.database.models.agent_version import AgentVersion


class Agent(UUIDMixin, TimestampMixin, Base):
    """draft (no published version yet) | active (has one) | archived."""

    __tablename__ = "agents"
    __table_args__ = (Index("ix_agents_organization_id_status", "organization_id", "status"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))  # e.g. "Rihla", "Dawa"
    description: Mapped[str | None] = mapped_column(Text, default=None)
    industry: Mapped[str] = mapped_column(String(32), default="travel", server_default=text("'travel'"))
    status: Mapped[str] = mapped_column(String(16), default="draft", server_default=text("'draft'"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)

    versions: Mapped[list["AgentVersion"]] = relationship(
        back_populates="agent", order_by="AgentVersion.version_number.desc()", cascade="all, delete-orphan", passive_deletes=True
    )
