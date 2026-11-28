"""The clinic details an organization gives its healthcare assistant (name, address, phone, hours, specialties).

They live on the organization row, nullable. A value that is missing, empty or only spaces is not a configured value: it is stored as NULL,
so "configured" can always be tested with `is not None`. The healthcare tools use these first, then the CLINIC_* environment variables
(a deployment-wide fallback), then "Non configuré".
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Organization

CLINIC_FIELDS = ("clinic_name", "clinic_address", "clinic_phone", "clinic_hours", "clinic_specialties")
MAX_LENGTHS = {"clinic_name": 120, "clinic_address": 300, "clinic_phone": 40, "clinic_hours": 200, "clinic_specialties": 500}


def clean(value: Any) -> str | None:
    """A configured value, or None: text is trimmed (inner whitespace kept), and nothing-but-spaces is nothing."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def as_dict(organization: Organization) -> dict[str, str | None]:
    return {field: clean(getattr(organization, field)) for field in CLINIC_FIELDS}


async def get_clinic_fields(db: AsyncSession, organization_id: uuid.UUID) -> dict[str, str | None]:
    """The five fields of one organization (all None when it has none, or does not exist). Only this organization's row is read."""
    columns = [getattr(Organization, field) for field in CLINIC_FIELDS]
    row = (await db.execute(select(*columns).where(Organization.id == organization_id))).first()
    return {field: clean(value) for field, value in zip(CLINIC_FIELDS, row)} if row else dict.fromkeys(CLINIC_FIELDS)


async def update_clinic_fields(db: AsyncSession, organization: Organization, changes: dict[str, Any]) -> list[str]:
    """Sets the fields that are in `changes` (the others are untouched; None or blank clears one). Returns the names that were given."""
    for field, value in changes.items():
        if field not in CLINIC_FIELDS:
            raise KeyError(field)
        setattr(organization, field, clean(value))
    await db.flush()
    return list(changes)
