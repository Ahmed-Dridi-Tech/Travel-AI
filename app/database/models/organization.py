"""Organization model: a tenant. Every tenant-owned row carries its organization's id."""

from typing import Any

from sqlalchemy import String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, TimestampMixin, UUIDMixin


class Organization(UUIDMixin, TimestampMixin, Base):
    """A travel agency, clinic or real-estate agency using Rihla."""

    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50), unique=True, index=True)  # url-safe, e.g. "nexusvoice-travel"
    industry: Mapped[str] = mapped_column(String(32), default="travel", server_default=text("'travel'"))  # travel | medical | realestate
    plan: Mapped[str] = mapped_column(String(32), default="free", server_default=text("'free'"))  # free | starter | pro (BillingService.PLAN_LIMITS; an unknown name counts as free)
    status: Mapped[str] = mapped_column(String(16), default="active", server_default=text("'active'"))  # active | suspended | deleted
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
