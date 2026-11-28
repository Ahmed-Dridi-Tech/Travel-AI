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
from app.services import workflow_engine as engine
from app.services.errors import ConflictError, NotFoundError
from app.services.inquiry_rules import (  # noqa: F401 - re-exported: the rules live in one place for the routes and the workflow actions
    AWAITING_DECISION,
    REOPENING_STATUSES,
    ROUTE_SEPARATOR,
    TERMINAL_STATUSES,
    notify_customer_confirmation,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inquiries", tags=["inquiries"])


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
) -> "tuple[Inquiry, engine.WorkflowExecution | None]":
    inquiry = await _load_for_update(db, inquiry_id, ctx.org_id)
    who = ctx.actor_name or who  # a signed-in decider cannot be impersonated by the request body
    if inquiry.status not in AWAITING_DECISION:  # a decision is final: no double approvals, no flipping approved <-> rejected
        raise HTTPException(status_code=409, detail=f"Inquiry is already {inquiry.status.value}")
    if (execution := await _decide_in_workflow(db, ctx, inquiry, status, notes, who, customer_phone)) is not None:
        await audit_service.record(
            db, f"inquiry.{status.value}", organization_id=ctx.org_id, user_id=ctx.user.id if ctx.user else None,
            resource_type="inquiry", resource_id=inquiry.id, payload={"source": ctx.source, "by": who, "via": "workflow"},
        )
        return inquiry, execution
    values: dict[str, object] = {"status": status, "approved_by": who, "approved_at": utcnow(), "approval_notes": notes}
    if customer_phone:
        values["customer_phone"] = customer_phone  # the agent confirmed or corrected the number
    inquiry = await inquiry_repo.update(db, inquiry, **values)
    await audit_service.record(
        db, f"inquiry.{status.value}", organization_id=ctx.org_id, user_id=ctx.user.id if ctx.user else None,
        resource_type="inquiry", resource_id=inquiry.id, payload={"source": ctx.source, "by": who},
    )
    return inquiry, None


async def _decide_in_workflow(
    db: AsyncSession, ctx: OrgContext, inquiry: Inquiry, status: InquiryStatusEnum, notes: str | None, who: str | None,
    customer_phone: str | None,
) -> "engine.WorkflowExecution | None":
    """When the inquiry's workflow is waiting for a human, this decision IS that approval: the engine records it, updates the inquiry
    and runs what follows (telling the customer); the finished execution is returned. None when the inquiry has no workflow waiting
    (the route decides itself)."""
    if inquiry.workflow_execution_id is None:
        return None
    try:
        execution = await engine.advance_to_decision(db, inquiry.workflow_execution_id)  # the approver can beat the background start
    except (NotFoundError, ConflictError):
        return None
    if execution.status != "waiting_human" or execution.organization_id != ctx.org_id:
        return None
    try:
        decided = await engine.resume_after_approval(
            db, execution.id, status.value, ctx.user.id if ctx.user else None, notes, org_id=ctx.org_id, decided_by_name=who,
            customer_phone=customer_phone,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await db.refresh(inquiry)
    return decided


def _workflow_whatsapp_result(execution_context: dict[str, object], inquiry: Inquiry) -> str:
    """What the workflow's customer-notification step reported ("sent", "failed", ...); what a missing one would have been."""
    for output in execution_context.values():
        if isinstance(output, dict) and output.get("whatsapp") in ("sent", "failed", "no_phone", "not_configured"):
            return str(output["whatsapp"])
    return "no_phone" if not inquiry.customer_phone else "not_configured"


async def _notify_customer(whatsapp: WhatsAppService | None, inquiry: Inquiry) -> str:
    """WhatsApp confirmation after an approval: "sent", "failed", "no_phone" or "not_configured". Never raises."""
    return await notify_customer_confirmation(whatsapp, inquiry)


async def _start_approved_workflow(db: AsyncSession, ctx: OrgContext, inquiry: Inquiry) -> None:
    """An approval starts the organization's `inquiry_approved` workflow, if it has one. Never breaks the approval."""
    try:
        payload = {"inquiry_id": str(inquiry.id), "customer_phone": inquiry.customer_phone, "intent": f"{inquiry.inquiry_type.value}_inquiry"}
        async with db.begin_nested():
            await engine.trigger_workflow(db, ctx.org_id, "inquiry_approved", payload, f"inquiry_approved:{inquiry.id}", inquiry.id)
        await db.commit()
        engine.start_pending_runs(db)
    except engine.WorkflowLimitError as exc:
        logger.warning("Inquiry %s approved without its workflow: %s", inquiry.id, exc)
    except Exception:  # noqa: BLE001
        logger.exception("Could not start the inquiry_approved workflow")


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
    inquiry, execution = await _decide(db, ctx, inquiry_id, InquiryStatusEnum.APPROVED, body.notes, body.approved_by, body.customer_phone)
    await db.commit()  # the approval is saved before anyone is told about it, and the row lock is released
    if execution is not None:
        result = _workflow_whatsapp_result(execution.context, inquiry)  # the workflow has already told the customer
    else:
        result = await _notify_customer(whatsapp, inquiry)
    await _start_approved_workflow(db, ctx, inquiry)
    return ApproveResponse(**to_out(inquiry).model_dump(), whatsapp=result)  # type: ignore[arg-type]


@router.patch("/{inquiry_id}/reject", response_model=InquiryOut)
async def reject(
    inquiry_id: uuid.UUID, body: RejectRequest, ctx: OrgContext = Depends(get_agency_context), db: AsyncSession = Depends(get_db),
) -> InquiryOut:
    """A human declines the inquiry."""
    inquiry, _ = await _decide(db, ctx, inquiry_id, InquiryStatusEnum.REJECTED, body.notes, body.approved_by)
    return to_out(inquiry)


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
