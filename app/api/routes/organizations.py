"""Organizations: create, read, update, members and API keys. Every route that names an organization checks that the
caller is an active member of it (HTTP 403 otherwise) and, for changes, that their role allows it."""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_org_member, get_current_user, require_role
from app.core.security import generate_api_key
from app.database.models import ApiKey, Membership, Organization, User
from app.database.session import get_db
from app.schemas.auth import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    MemberOut,
    MembershipOut,
    OrganizationCreate,
    OrganizationOut,
    OrganizationUpdate,
    api_key_display,
)
from app.services import audit_service
from app.services.identity_service import create_organization

router = APIRouter(prefix="/organizations", tags=["organizations"])

admin_only = require_role("admin", "owner")


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _key_out(key: ApiKey) -> ApiKeyOut:
    return ApiKeyOut(
        id=key.id, name=key.name, key_prefix=key.key_prefix, display=api_key_display(key.key_prefix), is_active=key.is_active,
        last_used_at=key.last_used_at, expires_at=key.expires_at, created_at=key.created_at,
    )


@router.post("", response_model=MembershipOut, status_code=status.HTTP_201_CREATED)
async def create(
    body: OrganizationCreate, request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> MembershipOut:
    """Another organization for the signed-in user, who becomes its owner."""
    organization = await create_organization(db, body.name.strip(), body.industry, user.id)
    await audit_service.record(
        db, "organization.created", organization_id=organization.id, user_id=user.id, resource_type="organization",
        resource_id=organization.id, ip_address=_ip(request),
    )
    return MembershipOut(organization=OrganizationOut.model_validate(organization), role="owner")


@router.get("/{org_id}", response_model=OrganizationOut)
async def read(member: Membership = Depends(get_current_org_member)) -> OrganizationOut:
    return OrganizationOut.model_validate(member.organization)


@router.patch("/{org_id}", response_model=OrganizationOut)
async def update(
    body: OrganizationUpdate, request: Request, member: Membership = Depends(admin_only), db: AsyncSession = Depends(get_db),
) -> OrganizationOut:
    """Name, industry and settings. (The slug, plan and status are not editable here.)"""
    organization = await db.get(Organization, member.organization_id)
    changed = [name for name in ("name", "industry", "settings") if getattr(body, name) is not None]
    if body.name is not None:
        organization.name = body.name.strip()  # type: ignore[union-attr]
    if body.industry is not None:
        organization.industry = body.industry  # type: ignore[union-attr]
    if body.settings is not None:
        organization.settings = body.settings  # type: ignore[union-attr]
    await db.flush()
    await db.refresh(organization)
    await audit_service.record(
        db, "organization.updated", organization_id=member.organization_id, user_id=member.user_id,
        resource_type="organization", resource_id=member.organization_id, payload={"fields": changed}, ip_address=_ip(request),
    )
    return OrganizationOut.model_validate(organization)


@router.get("/{org_id}/members", response_model=list[MemberOut])
async def members(member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db)) -> list[MemberOut]:
    rows = (
        await db.execute(
            select(Membership).where(Membership.organization_id == member.organization_id).order_by(Membership.created_at)
        )
    ).scalars().all()
    return [
        MemberOut(
            user_id=m.user_id, email=m.user.email, full_name=m.user.full_name, role=m.role, is_active=m.is_active,
            joined_at=m.created_at,
        )
        for m in rows
    ]


@router.post("/{org_id}/api-keys", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    body: ApiKeyCreate, request: Request, member: Membership = Depends(admin_only), db: AsyncSession = Depends(get_db),
) -> ApiKeyCreated:
    """The full key is in this response and nowhere else: only its hash is stored."""
    full_key, prefix, key_hash = generate_api_key()
    key = ApiKey(
        organization_id=member.organization_id, name=body.name.strip(), key_prefix=prefix, key_hash=key_hash,
        created_by=member.user_id,
    )
    db.add(key)
    await db.flush()
    await db.refresh(key)
    await audit_service.record(
        db, "api_key.created", organization_id=member.organization_id, user_id=member.user_id, resource_type="api_key",
        resource_id=key.id, payload={"name": key.name, "prefix": prefix}, ip_address=_ip(request),
    )
    return ApiKeyCreated(**_key_out(key).model_dump(), key=full_key)


@router.get("/{org_id}/api-keys", response_model=list[ApiKeyOut])
async def list_api_keys(member: Membership = Depends(admin_only), db: AsyncSession = Depends(get_db)) -> list[ApiKeyOut]:
    keys = (
        await db.execute(select(ApiKey).where(ApiKey.organization_id == member.organization_id).order_by(ApiKey.created_at.desc()))
    ).scalars().all()
    return [_key_out(k) for k in keys]


@router.delete("/{org_id}/api-keys/{key_id}", response_model=ApiKeyOut)
async def revoke_api_key(
    key_id: uuid.UUID, request: Request, member: Membership = Depends(admin_only), db: AsyncSession = Depends(get_db),
) -> ApiKeyOut:
    """Deactivates the key (the row stays, for the audit trail). Another organization's key is a 404."""
    key = (
        await db.execute(select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == member.organization_id))
    ).scalar_one_or_none()
    if key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    key.is_active = False
    await db.flush()
    await audit_service.record(
        db, "api_key.revoked", organization_id=member.organization_id, user_id=member.user_id, resource_type="api_key",
        resource_id=key.id, payload={"name": key.name, "prefix": key.key_prefix, "at": datetime.now(timezone.utc).isoformat()},
        ip_address=_ip(request),
    )
    return _key_out(key)
