"""Agency endpoints for the human-in-the-loop approval of flight/hotel inquiries, for the caller's organization only.

Same credentials as the analytics endpoint (JWT of an operator or above, organization API key, or the legacy shared key).
An inquiry of another organization is "not found" (404), never readable and never decidable. Who decided is taken from the
signed-in user, not from the request body; the body's `approved_by` is used only by API-key callers."""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import OrgContext, get_agency_context
from app.database.models import Inquiry, InquiryStatusEnum, InquiryTypeEnum
from app.database.models.base import utcnow
from app.database.repositories import inquiry_repo
from app.database.session import get_db
from app.integrations.whatsapp import WhatsAppService, get_whatsapp_service
from app.schemas.inquiries import ApproveRequest, ApproveResponse, InquiryOut, PendingCount, RejectRequest, StatusUpdate
from app.services import audit_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inquiries", tags=["inquiries"])

AWAITING_DECISION = {InquiryStatusEnum.PENDING_APPROVAL, InquiryStatusEnum.PENDING}  # PENDING: inquiries from before the workflow
TERMINAL_STATUSES = {
    InquiryStatusEnum.APPROVED, InquiryStatusEnum.REJECTED, InquiryStatusEnum.CLOSED, InquiryStatusEnum.HANDLED,
}  # a decided or finished inquiry never goes back to the queue (it would be decided, and the customer told, twice)
REOPENING_STATUSES = {InquiryStatusEnum.PENDING, InquiryStatusEnum.PENDING_APPROVAL}
ROUTE_SEPARATOR = " → "


def to_out(inquiry: Inquiry) -> InquiryOut:
    """Flight routes are stored as "Tunis → Paris"; the API reports origin and destination separately."""
    origin: str | None = None
    destination = inquiry.destination
    if inquiry.inquiry_type == InquiryTypeEnum.FLIGHT and destination and ROUTE_SEPARATOR in destination:
        origin, destination = (part.strip() for part in destination.split(ROUTE_SEPARATOR, 1))
    return InquiryOut(
        id=inquiry.id, inquiry_type=inquiry.inquiry_type.value, status=inquiry.status.value,
        destination=destination, origin=origin, departure_date=inquiry.departure_date, return_date=inquiry.return_date,
        travelers=inquiry.travelers, budget=inquiry.budget, language=inquiry.language, raw_message=inquiry.raw_message,
        customer_phone=inquiry.customer_phone,
        customer_name=inquiry.customer_name,
        callback_time=inquiry.callback_time,
        agent_summary=inquiry.agent_summary, agent_recommendation=inquiry.agent_recommendation,
        approved_by=inquiry.approved_by, approved_at=inquiry.approved_at, approval_notes=inquiry.approval_notes,
        created_at=inquiry.created_at,
    )


async def _load_for_update(db: AsyncSession, inquiry_id: uuid.UUID, org_id: uuid.UUID) -> Inquiry:
    inquiry = await inquiry_repo.get_for_update(db, inquiry_id, org_id=org_id)
    if inquiry is None:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    return inquiry


def get_whatsapp() -> WhatsAppService | None:
    """Dependency: the WhatsApp service, or None when Twilio is not configured (overridable in tests)."""
    try:
        return get_whatsapp_service()
    except Exception:  # noqa: BLE001 - a broken Twilio setup must never block an approval
        logger.exception("WhatsApp service could not be created")
        return None


async def _decide(
    db: AsyncSession, ctx: OrgContext, inquiry_id: uuid.UUID, status: InquiryStatusEnum, notes: str | None, who: str | None,
    customer_phone: str | None = None,
) -> Inquiry:
    inquiry = await _load_for_update(db, inquiry_id, ctx.org_id)
    who = ctx.actor_name or who  # a signed-in decider cannot be impersonated by the request body
    if inquiry.status not in AWAITING_DECISION:  # a decision is final: no double approvals, no flipping approved <-> rejected
        raise HTTPException(status_code=409, detail=f"Inquiry is already {inquiry.status.value}")
    values: dict[str, object] = {"status": status, "approved_by": who, "approved_at": utcnow(), "approval_notes": notes}
    if customer_phone:
        values["customer_phone"] = customer_phone  # the agent confirmed or corrected the number
    inquiry = await inquiry_repo.update(db, inquiry, **values)
    await audit_service.record(
        db, f"inquiry.{status.value}", organization_id=ctx.org_id, user_id=ctx.user.id if ctx.user else None,
        resource_type="inquiry", resource_id=inquiry.id, payload={"source": ctx.source, "by": who},
    )
    return inquiry


async def _notify_customer(whatsapp: WhatsAppService | None, inquiry: Inquiry) -> str:
    """WhatsApp confirmation after an approval: "sent", "failed", "no_phone" or "not_configured". Never raises."""
    if not inquiry.customer_phone:
        return "no_phone"
    if whatsapp is None:
        return "not_configured"
    out = to_out(inquiry)
    try:
        sent = await whatsapp.send_confirmation(
            to_phone=inquiry.customer_phone,
            inquiry_type=out.inquiry_type,
            details={
                "origin": out.origin, "destination": out.destination, "departure_date": out.departure_date,
                "return_date": out.return_date, "travelers": out.travelers,
            },
            reference=str(inquiry.id)[:8].upper(),
            language=inquiry.language,
        )
    except Exception:  # noqa: BLE001 - the approval stands whatever happens to the notification
        logger.exception("WhatsApp confirmation failed for inquiry %s", inquiry.id)
        return "failed"
    return "sent" if sent else "failed"


@router.get("", response_model=list[InquiryOut])
async def list_inquiries(
    status: InquiryStatusEnum | None = Query(default=None, description="e.g. pending_approval"),
    limit: int = Query(20, ge=1, le=100),
    ctx: OrgContext = Depends(get_agency_context),
    db: AsyncSession = Depends(get_db),
) -> list[InquiryOut]:
    """Inquiries, newest first, optionally restricted to one status."""
    return [to_out(i) for i in await inquiry_repo.list_filtered(db, status, limit, org_id=ctx.org_id)]


@router.get("/pending-count", response_model=PendingCount)
async def pending_count(ctx: OrgContext = Depends(get_agency_context), db: AsyncSession = Depends(get_db)) -> PendingCount:
    """How many inquiries wait for a decision (a cheap call for the dashboard badge)."""
    return PendingCount(pending_approvals=await inquiry_repo.count_by_status(db, InquiryStatusEnum.PENDING_APPROVAL, org_id=ctx.org_id))


@router.patch("/{inquiry_id}/approve", response_model=ApproveResponse)
async def approve(
    inquiry_id: uuid.UUID, body: ApproveRequest, ctx: OrgContext = Depends(get_agency_context), db: AsyncSession = Depends(get_db),
    whatsapp: WhatsAppService | None = Depends(get_whatsapp),
) -> ApproveResponse:
    """A human confirms the inquiry; the customer then gets a WhatsApp confirmation when we have their number."""
    inquiry = await _decide(db, ctx, inquiry_id, InquiryStatusEnum.APPROVED, body.notes, body.approved_by, body.customer_phone)
    await db.commit()  # the approval is saved before anyone is told about it, and the row lock is released
    result = await _notify_customer(whatsapp, inquiry)
    return ApproveResponse(**to_out(inquiry).model_dump(), whatsapp=result)  # type: ignore[arg-type]


@router.patch("/{inquiry_id}/reject", response_model=InquiryOut)
async def reject(
    inquiry_id: uuid.UUID, body: RejectRequest, ctx: OrgContext = Depends(get_agency_context), db: AsyncSession = Depends(get_db),
) -> InquiryOut:
    """A human declines the inquiry."""
    return to_out(await _decide(db, ctx, inquiry_id, InquiryStatusEnum.REJECTED, body.notes, body.approved_by))


@router.patch("/{inquiry_id}/status", response_model=InquiryOut)
async def update_status(
    inquiry_id: uuid.UUID, body: StatusUpdate, ctx: OrgContext = Depends(get_agency_context), db: AsyncSession = Depends(get_db),
) -> InquiryOut:
    """Any other transition (for example approved -> handled), or adding notes without deciding."""
    inquiry = await _load_for_update(db, inquiry_id, ctx.org_id)
    target = InquiryStatusEnum(body.status)
    if inquiry.status in TERMINAL_STATUSES and target in REOPENING_STATUSES:
        raise HTTPException(status_code=409, detail="Inquiry is already in a terminal state and cannot be reopened.")
    values: dict[str, object] = {"status": target}
    if body.notes is not None:
        values["approval_notes"] = body.notes
    inquiry = await inquiry_repo.update(db, inquiry, **values)
    await audit_service.record(
        db, "inquiry.status_changed", organization_id=ctx.org_id, user_id=ctx.user.id if ctx.user else None,
        resource_type="inquiry", resource_id=inquiry.id, payload={"source": ctx.source, "status": target.value},
    )
    return to_out(inquiry)
