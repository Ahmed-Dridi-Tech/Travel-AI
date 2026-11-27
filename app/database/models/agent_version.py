"""Agent version: the behaviour of an agent at one point in time. A draft can still be edited by creating a newer one;
a published version (published_at set) is never changed."""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import Base, CreatedAtMixin, UUIDMixin
from app.industry_packs.registry import effective_instructions, effective_language_config, effective_tool_config

if TYPE_CHECKING:
    from app.database.models.agent import Agent


class AgentVersion(UUIDMixin, CreatedAtMixin, Base):
    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version_number"),)

    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    version_number: Mapped[int] = mapped_column(Integer)  # 1, 2, 3...
    instructions: Mapped[str] = mapped_column(Text)  # the system prompt body
    greeting: Mapped[str | None] = mapped_column(String(500), default=None)
    language_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))  # {"primary": "fr", "supported": [...]}
    tool_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))  # {"enabled_tools": [...]}
    industry_pack: Mapped[str | None] = mapped_column(String(32), default=None)  # a named pack (app/industry_packs): its tools, prompt and language apply
    memory_config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))  # {"turns": 5, "rescue": true}
    knowledge_base_ids: Mapped[list[Any]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))  # knowledge base ids
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)  # None = draft
    published_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    evaluation_score: Mapped[float | None] = mapped_column(Float, default=None)

    agent: Mapped["Agent"] = relationship(back_populates="versions", lazy="joined")

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    # What actually runs: the version's own configuration with its industry pack (if any) applied. Without a pack these are the stored
    # values, unchanged.
    @property
    def effective_tool_config(self) -> dict[str, Any]:
        return effective_tool_config(self.tool_config, self.industry_pack)

    @property
    def effective_instructions(self) -> str:
        return effective_instructions(self.instructions, self.industry_pack)

    @property
    def effective_language_config(self) -> dict[str, Any]:
        return effective_language_config(self.language_config, self.industry_pack)
