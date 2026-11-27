"""Which inquiry status changes are allowed, and how the customer is told. Shared by the agency routes and the workflow actions, so a
workflow can never do what a person at the dashboard could not (no deciding twice, no reopening a finished request)."""

import logging
from typing import Any

from app.database.models import Inquiry, InquiryStatusEnum, InquiryTypeEnum
from app.services.errors import ConflictError

logger = logging.getLogger(__name__)

AWAITING_DECISION = {InquiryStatusEnum.PENDING_APPROVAL, InquiryStatusEnum.PENDING}  # PENDING: inquiries from before the workflow
TERMINAL_STATUSES = {
    InquiryStatusEnum.APPROVED, InquiryStatusEnum.REJECTED, InquiryStatusEnum.CLOSED, InquiryStatusEnum.HANDLED,
}  # a decided or finished inquiry never goes back to the queue (it would be decided, and the customer told, twice)
REOPENING_STATUSES = {InquiryStatusEnum.PENDING, InquiryStatusEnum.PENDING_APPROVAL}
DECISIONS = {InquiryStatusEnum.APPROVED, InquiryStatusEnum.REJECTED}
ROUTE_SEPARATOR = " → "


def check_transition(current: InquiryStatusEnum, target: InquiryStatusEnum) -> None:
    """ConflictError unless `current` -> `target` is allowed. The same status again is allowed (a repeated action changes nothing)."""
    if current == target:
        return
    if target in DECISIONS and current not in AWAITING_DECISION:  # a decision is final: no double approvals, no approved <-> rejected
        raise ConflictError(f"Inquiry is already {current.value}")
    if current in TERMINAL_STATUSES and target in REOPENING_STATUSES:
        raise ConflictError("Inquiry is already in a terminal state and cannot be reopened.")


def route_parts(inquiry: Inquiry) -> tuple[str | None, str | None]:
    """(origin, destination): flight routes are stored as "Tunis → Paris"."""
    destination = inquiry.destination
    if inquiry.inquiry_type == InquiryTypeEnum.FLIGHT and destination and ROUTE_SEPARATOR in destination:
        origin, destination = (part.strip() for part in destination.split(ROUTE_SEPARATOR, 1))
        return origin, destination
    return None, destination


async def notify_customer_confirmation(whatsapp: Any, inquiry: Inquiry) -> str:
    """WhatsApp confirmation after an approval: "sent", "failed", "no_phone" or "not_configured". Never raises."""
    if not inquiry.customer_phone:
        return "no_phone"
    if whatsapp is None:
        return "not_configured"
    origin, destination = route_parts(inquiry)
    try:
        sent = await whatsapp.send_confirmation(
            to_phone=inquiry.customer_phone,
            inquiry_type=inquiry.inquiry_type.value,
            details={
                "origin": origin, "destination": destination, "departure_date": inquiry.departure_date,
                "return_date": inquiry.return_date, "travelers": inquiry.travelers,
            },
            reference=str(inquiry.id)[:8].upper(),
            language=inquiry.language,
        )
    except Exception:  # noqa: BLE001 - the approval stands whatever happens to the notification
        logger.exception("WhatsApp confirmation failed for inquiry %s", inquiry.id)
        return "failed"
    return "sent" if sent else "failed"
