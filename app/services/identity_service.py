"""Users, organizations and memberships: the operations the auth and organization routes share."""

import re
import secrets
import unicodedata
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Membership, Organization, User

SLUG_MAX = 50


def slugify(name: str) -> str:
    """url-safe, lower-case, ascii: "Agence Sahara & Fils" -> "agence-sahara-fils". Never empty ("org")."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:SLUG_MAX].strip("-")
    return slug or "org"


async def unique_slug(db: AsyncSession, name: str) -> str:
    """slugify(name), with a short random suffix when another organization already has it."""
    base = slugify(name)
    slug = base
    while (await db.execute(select(Organization.id).where(Organization.slug == slug))).first() is not None:
        suffix = secrets.token_hex(2)
        slug = f"{base[: SLUG_MAX - len(suffix) - 1]}-{suffix}"
    return slug


async def find_user_by_email(db: AsyncSession, email: str) -> User | None:
    return (await db.execute(select(User).where(User.email == email.strip().lower()))).scalar_one_or_none()


async def create_organization(db: AsyncSession, name: str, industry: str, owner_id: uuid.UUID) -> Organization:
    """An organization and its owner membership, in the caller's transaction."""
    organization = Organization(name=name, slug=await unique_slug(db, name), industry=industry)
    db.add(organization)
    await db.flush()
    db.add(Membership(organization_id=organization.id, user_id=owner_id, role="owner"))
    await db.flush()
    return organization


async def active_memberships(db: AsyncSession, user_id: uuid.UUID) -> list[Membership]:
    """The user's memberships in organizations that are still open, oldest first."""
    rows = (
        await db.execute(select(Membership).where(Membership.user_id == user_id, Membership.is_active.is_(True)).order_by(Membership.created_at))
    ).scalars().all()
    return [m for m in rows if m.organization.status == "active"]
