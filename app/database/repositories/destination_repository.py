"""Destination queries. Filtered by organization, with the demo organization's catalogue as the shared base: an
organization sees its own destinations plus the curated Tunisian ones until it has its own catalogue.

`org_id` defaults to the demo organization only so that code which is not tenant-aware yet (seed scripts, older tests)
keeps working; every request path passes it explicitly."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.constants import DEMO_ORG_ID
from app.database.models import Destination
from app.database.repositories.base import BaseRepository

_NAME_COLUMN_BY_LANGUAGE: dict[str, InstrumentedAttribute[str]] = {
    "fr": Destination.name_fr,
    "tun_lat": Destination.name_fr,  # Arabizi has no stored names; Latin spellings follow French
    "en": Destination.name_en,
    "ar": Destination.name_ar,
    "tun_ar": Destination.name_ar,
}


def _visible(org_id: uuid.UUID):  # type: ignore[no-untyped-def]
    """The organization's own destinations and the shared catalogue."""
    return Destination.org_id.in_({org_id, DEMO_ORG_ID})


class DestinationRepository(BaseRepository[Destination]):
    """Data access for the local destinations catalogue."""

    def __init__(self) -> None:
        super().__init__(Destination)

    async def get_by_slug(self, db: AsyncSession, slug: str, org_id: uuid.UUID = DEMO_ORG_ID) -> Destination | None:
        """Return the destination with this slug (the organization's own before the shared one), or None."""
        result = await db.execute(
            select(Destination).where(_visible(org_id), Destination.slug == slug).order_by((Destination.org_id == org_id).desc()).limit(1)
        )
        return result.scalar_one_or_none()

    async def search_by_name(
        self, db: AsyncSession, query: str, language: str = "fr", active_only: bool = True, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> list[Destination]:
        """Case-insensitive substring match on the name column matching `language`."""
        column = _NAME_COLUMN_BY_LANGUAGE.get(language, Destination.name_fr)
        stmt = select(Destination).where(_visible(org_id), column.icontains(query.strip(), autoescape=True))
        if active_only:
            stmt = stmt.where(Destination.active.is_(True))
        result = await db.execute(stmt.order_by(Destination.name_fr))
        return list(result.scalars().all())

    async def get_by_tags(
        self, db: AsyncSession, tags: list[str], active_only: bool = True, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> list[Destination]:
        """Destinations sharing at least one tag (PostgreSQL array overlap, &&)."""
        if not tags:
            return []
        stmt = select(Destination).where(_visible(org_id), Destination.tags.overlap(tags))
        if active_only:
            stmt = stmt.where(Destination.active.is_(True))
        result = await db.execute(stmt.order_by(Destination.name_fr))
        return list(result.scalars().all())

    async def get_all_active(self, db: AsyncSession, org_id: uuid.UUID = DEMO_ORG_ID) -> list[Destination]:
        """All active destinations ordered by French name."""
        result = await db.execute(
            select(Destination).where(_visible(org_id), Destination.active.is_(True)).order_by(Destination.name_fr)
        )
        return list(result.scalars().all())
