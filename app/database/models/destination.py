"""Destination model: the local source of truth for destination facts."""

from sqlalchemy import Boolean, CheckConstraint, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, OrgOwnedMixin, CreatedAtMixin, UUIDMixin


class Destination(OrgOwnedMixin, UUIDMixin, CreatedAtMixin, Base):
    """Curated Tunisian destination. The LLM may only cite data stored here."""

    __tablename__ = "destinations"
    __table_args__ = (
        UniqueConstraint("org_id", "slug"),  # a slug is unique inside an organization (the shared catalogue is the demo organization's)
        CheckConstraint(
            "best_months <@ ARRAY[1,2,3,4,5,6,7,8,9,10,11,12]", name="best_months_valid"
        ),
    )

    slug: Mapped[str] = mapped_column(String(64), index=True)
    name_fr: Mapped[str] = mapped_column(String(128))
    name_ar: Mapped[str] = mapped_column(String(128))
    name_en: Mapped[str] = mapped_column(String(128))
    region: Mapped[str] = mapped_column(String(64))
    description_fr: Mapped[str | None] = mapped_column(Text, default=None)
    description_en: Mapped[str | None] = mapped_column(Text, default=None)
    tags: Mapped[list[str]] = mapped_column(
        ARRAY(String), default=list, server_default=text("'{}'")
    )
    best_months: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=list, server_default=text("'{}'")
    )
    avg_budget_tnd: Mapped[int | None] = mapped_column(default=None)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
