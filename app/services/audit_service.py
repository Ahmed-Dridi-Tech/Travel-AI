"""Audit trail: one row per state-changing action. The payload must never hold a password, token or API key."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import AuditLog

_FORBIDDEN_KEYS = {"password", "hashed_password", "token", "access_token", "refresh_token", "key", "api_key", "key_hash", "secret"}


def _clean(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Drops any key that looks like a credential, so a careless caller cannot write one to the log."""
    return {k: v for k, v in (payload or {}).items() if k.lower() not in _FORBIDDEN_KEYS}


async def record(
    db: AsyncSession,
    action: str,
    *,
    organization_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> AuditLog:
    """Adds the entry to the caller's transaction (it commits or rolls back with the action it describes)."""
    entry = AuditLog(
        organization_id=organization_id, user_id=user_id, action=action, resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None, payload=_clean(payload), ip_address=ip_address,
    )
    db.add(entry)
    await db.flush()
    return entry
