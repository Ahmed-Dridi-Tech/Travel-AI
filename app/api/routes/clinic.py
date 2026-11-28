"""The clinic details of the organization's healthcare assistant. Under /organizations/{org_id}: the caller must be an active member of
that organization (403 otherwise). Operators read; admins and owners change."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database.models import Membership, Organization
from app.database.session import get_db
from app.services import audit_service, clinic_service
from app.services.clinic_service import MAX_LENGTHS

router = APIRouter(prefix="/organizations/{org_id}", tags=["clinic"])

operator_up = require_role("operator", "admin", "owner")
admin_up = require_role("admin", "owner")


class ClinicConfig(BaseModel):
    clinic_name: str | None
    clinic_address: str | None
    clinic_phone: str | None
    clinic_hours: str | None
    clinic_specialties: str | None = Field(description="comma-separated")


class ClinicConfigUpdate(BaseModel):
    """Only the fields that are sent are changed; sending null (or blank text) clears one."""

    model_config = ConfigDict(extra="forbid")

    clinic_name: str | None = Field(default=None, max_length=MAX_LENGTHS["clinic_name"])
    clinic_address: str | None = Field(default=None, max_length=MAX_LENGTHS["clinic_address"])
    clinic_phone: str | None = Field(default=None, max_length=MAX_LENGTHS["clinic_phone"])
    clinic_hours: str | None = Field(default=None, max_length=MAX_LENGTHS["clinic_hours"])
    clinic_specialties: str | None = Field(default=None, max_length=MAX_LENGTHS["clinic_specialties"])


async def _organization(db: AsyncSession, org_id: Any) -> Organization:
    org = await db.get(Organization, org_id)
    if org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    return org


@router.get("/clinic-config", response_model=ClinicConfig)
async def get_clinic_config(member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> dict[str, str | None]:
    """The clinic details this organization has set (null for each one it has not). The assistant falls back to the CLINIC_* environment
    variables, then to "Non configuré", for the ones that are null."""
    return clinic_service.as_dict(await _organization(db, member.organization_id))


@router.patch("/clinic-config", response_model=ClinicConfig)
async def update_clinic_config(
    body: ClinicConfigUpdate, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db),
) -> dict[str, str | None]:
    """Partial update: only the fields in the body change. An unknown field is a 422."""
    org = await _organization(db, member.organization_id)
    changed = await clinic_service.update_clinic_fields(db, org, {k: getattr(body, k) for k in body.model_fields_set})
    if changed:
        await audit_service.record(
            db, "organization.clinic_config.updated", organization_id=member.organization_id, user_id=member.user_id,
            resource_type="organization", resource_id=member.organization_id, payload={"fields": changed},  # the names, not the values
        )
    return clinic_service.as_dict(org)
