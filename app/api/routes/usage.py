"""What the organization has used, against its plan. Under /organizations/{org_id}: the caller must be an active member of that
organization (403 otherwise). The month's report is for operators and above; the raw event log is for admins and owners only."""

import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database.models import Membership, Organization, UsageEvent
from app.database.session import get_db
from app.services.billing_service import BillingService

router = APIRouter(prefix="/organizations/{org_id}", tags=["usage"])

operator_up = require_role("operator", "admin", "owner")
admin_up = require_role("admin", "owner")


class UsageLine(BaseModel):
    used: int
    limit: int = Field(description="-1 = unlimited")
    pct: float


class UsageReport(BaseModel):
    plan: str
    period: str = Field(description="UTC month, YYYY-MM")
    usage: dict[str, UsageLine]
    resources: dict[str, UsageLine]


class UsageEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_type: str
    quantity: int
    model: str | None
    conversation_id: uuid.UUID | None
    agent_version_id: uuid.UUID | None
    metadata: dict[str, Any] | None = Field(default=None, validation_alias="extra")
    recorded_at: datetime


class UsageEventPage(BaseModel):
    items: list[UsageEventOut]
    total: int
    limit: int
    offset: int


@router.get("/usage", response_model=UsageReport)
async def get_usage(
    year: int | None = Query(default=None, ge=2000, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
    member: Membership = Depends(operator_up),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """The month's usage against the organization's plan (default: the current UTC month): used, limit (-1 = unlimited) and percentage
    for each metered kind, and the same for agents, knowledge bases and team members."""
    org = await db.get(Organization, member.organization_id)
    if org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    if (year is None) != (month is None):
        now = datetime.now(timezone.utc)
        year, month = year or now.year, month or now.month
    return await BillingService.get_usage_report(db, member.organization_id, org.plan, year, month)


class BillingOut(BaseModel):
    plan: str
    limits: dict[str, int] = Field(description="-1 = unlimited")
    usage: dict[str, int] = Field(description="this month, per metered kind")
    upgrade_available: bool
    upgrade_to: str | None
    upgrade_url: str = Field(description="a path of the dashboard")
    plans: dict[str, dict[str, int]] = Field(description="the limits of every plan, by plan name")


@router.get("/billing", response_model=BillingOut)
async def get_billing(member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """The organization's plan, its limits, this month's usage, and the plan it can move to. Limits are enforced: at the limit, chat
    answers 429, WhatsApp messages are not sent and workflows do not start."""
    org = await db.get(Organization, member.organization_id)
    if org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    return await BillingService.get_billing_summary(db, member.organization_id, org.plan)


@router.get("/usage/events", response_model=UsageEventPage)
async def list_usage_events(
    event_type: str | None = Query(default=None, max_length=32),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    member: Membership = Depends(admin_up),
    db: AsyncSession = Depends(get_db),
) -> UsageEventPage:
    """The usage log, newest first, for debugging (admins and owners only: it names conversations and agent versions)."""
    conditions = [UsageEvent.organization_id == member.organization_id]
    if event_type:
        conditions.append(UsageEvent.event_type == event_type)
    total = (await db.execute(select(func.count()).select_from(UsageEvent).where(*conditions))).scalar_one()
    rows = (
        await db.execute(select(UsageEvent).where(*conditions).order_by(UsageEvent.recorded_at.desc(), UsageEvent.id).limit(limit).offset(offset))
    ).scalars().all()
    return UsageEventPage(items=[UsageEventOut.model_validate(row) for row in rows], total=int(total), limit=limit, offset=offset)
