"""What an `action` node of a workflow can do. A fixed, built-in set: the workflow JSON only NAMES one of these, with parameters;
it never carries code and never makes the engine call a URL.

- send_whatsapp, create_task, http_webhook: write an OutboxEvent in the same transaction as the step. Nothing is sent from here:
  app/workers/outbox_processor.py delivers it later, with retries (so a tenant's `http_webhook` can never reach an arbitrary URL
  from the engine, and a message is never sent twice because a step was retried).
- update_inquiry_status: changes the inquiry's status through the same guard as the dashboard (inquiry_rules.check_transition).
- inquiry.* / notification.internal: the steps of the built-in "Inquiry Approval" workflow.

Every handler is `async (ctx, params) -> dict` (the dict is stored as the step's output); `handle_*` are the same logic written
against (db, execution, params)."""

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Inquiry, InquiryStatusEnum, OutboxEvent, WorkflowExecution
from app.database.models.base import utcnow
from app.services import inquiry_rules

logger = logging.getLogger(__name__)


class PermanentError(Exception):
    """A failure that retrying cannot fix (an unknown action, a broken graph, an inquiry that does not exist)."""


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def trigger_data(execution: WorkflowExecution) -> dict[str, Any]:
    """What started the execution (the payload given to trigger_workflow)."""
    payload = execution.trigger_payload or {}
    return payload if isinstance(payload, dict) else {}


def inquiry_id_of(execution: WorkflowExecution) -> uuid.UUID | None:
    return execution.inquiry_id or _uuid_or_none(trigger_data(execution).get("inquiry_id")) or _uuid_or_none((execution.context or {}).get("inquiry_id"))


async def load_inquiry(db: AsyncSession, execution: WorkflowExecution) -> Inquiry:
    """The execution's inquiry, only if it belongs to the execution's organization."""
    inquiry_id = inquiry_id_of(execution)
    inquiry = await db.get(Inquiry, inquiry_id) if inquiry_id else None
    if inquiry is None or inquiry.org_id != execution.organization_id:
        raise PermanentError("this workflow has no inquiry (of its organization) to act on")
    return inquiry


async def _queue(db: AsyncSession, execution: WorkflowExecution, event_type: str, payload: dict[str, Any]) -> OutboxEvent:
    event = OutboxEvent(organization_id=execution.organization_id, event_type=event_type, payload=payload)
    db.add(event)
    await db.flush()
    return event


def _phone(execution: WorkflowExecution, params: dict[str, Any]) -> str | None:
    context = execution.context or {}
    trigger = context.get("trigger") if isinstance(context.get("trigger"), dict) else {}
    for candidate in (params.get("phone"), trigger.get("customer_phone"), trigger_data(execution).get("customer_phone"), context.get("customer_phone")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


# ------------------------------------------------------------------ the four generic actions
async def handle_send_whatsapp(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """Queues a WhatsApp message (`template`, `variables`) for params.phone, or else the customer's phone from the trigger. Without
    any number nothing is queued and the step says so (the workflow goes on: a missing number is not a failure)."""
    phone = _phone(execution, params)
    if phone is None:
        return {"status": "skipped", "reason": "no_phone"}
    event = await _queue(db, execution, "whatsapp_message", {
        "phone": phone, "template": params.get("template"), "variables": params.get("variables", {}),
        "execution_id": str(execution.id), "inquiry_id": str(inquiry_id_of(execution)) if inquiry_id_of(execution) else None,
    })
    return {"outbox_event_id": str(event.id), "status": "queued"}


async def handle_update_inquiry_status(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """Moves the execution's inquiry to params.status, only if the dashboard would allow that change too."""
    try:
        target = InquiryStatusEnum(str(params.get("status", "")))
    except ValueError:
        raise PermanentError(f"unknown inquiry status {params.get('status')!r}") from None
    inquiry = await load_inquiry(db, execution)
    previous = inquiry.status
    try:
        inquiry_rules.check_transition(previous, target)
    except Exception as exc:  # ConflictError: retrying cannot make a finished inquiry open again
        raise PermanentError(str(exc)) from exc
    if previous != target:
        inquiry.status = target
        if target in inquiry_rules.DECISIONS:
            inquiry.approved_by, inquiry.approved_at = "workflow", utcnow()
        if params.get("notes"):
            inquiry.approval_notes = str(params["notes"])
        await db.flush()
    return {"inquiry_id": str(inquiry.id), "previous_status": previous.value, "new_status": target.value}


async def handle_create_task(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """Stub (Phase 4, the operations inbox): queues a `task_created` event."""
    event = await _queue(db, execution, "task_created", {"execution_id": str(execution.id), "params": params})
    return {"outbox_event_id": str(event.id), "status": "queued"}


async def handle_http_webhook(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """Stub (Phase 5): queues an `http_webhook` event. The engine never calls the URL itself."""
    event = await _queue(db, execution, "http_webhook", {"execution_id": str(execution.id), "params": params})
    return {"outbox_event_id": str(event.id), "status": "queued"}


async def handle_create_calendar_event(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """Books an event through the CALENDAR_PROVIDER (the default only logs it and returns a mock event). `params`: `title`, `start` (ISO
    date-time) or `start_in_hours` (from now), `duration_minutes` (default 30), `attendee_email`, `description`. A bad parameter, an unknown
    provider or a provider that is not built yet (Google, until Phase 6) is a permanent failure: retrying cannot fix it."""
    from datetime import timedelta

    from app.integrations.calendar import get_calendar_provider

    try:
        if params.get("start"):
            start = datetime.fromisoformat(str(params["start"]))
        else:
            start = utcnow() + timedelta(hours=float(params.get("start_in_hours", 24)))
        minutes = max(int(params.get("duration_minutes", 30)), 5)
    except (ValueError, TypeError) as exc:
        raise PermanentError(f"bad calendar parameters: {exc}") from exc
    try:
        event = await get_calendar_provider().create_event(
            str(params.get("title") or "Rendez-vous"), start, start + timedelta(minutes=minutes), params.get("attendee_email") or None,
            str(params["description"]) if params.get("description") else None,
        )
    except (NotImplementedError, ValueError) as exc:
        raise PermanentError(str(exc)) from exc
    return {"event": event, "status": "created"}


# ------------------------------------------------------------------ the steps of the built-in "Inquiry Approval" workflow
async def handle_inquiry_create(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """The inquiry was recorded by the agent before the workflow started: this step confirms it is there."""
    inquiry = await load_inquiry(db, execution)
    return {"inquiry_id": str(inquiry.id), "status": inquiry.status.value, "reference": str(inquiry.id)[:8].upper()}


async def handle_notification_internal(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """Tells the agency (an outbox event; the dashboard queue already shows it)."""
    inquiry_id = inquiry_id_of(execution)
    event = await _queue(db, execution, "notification.internal", {
        "message": params.get("message", "New inquiry pending approval"), "inquiry_id": str(inquiry_id) if inquiry_id else None,
        "execution_id": str(execution.id),
    })
    return {"outbox_event_id": str(event.id), "status": "queued"}


async def handle_notify_customer(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """The WhatsApp confirmation of an approved inquiry, sent now exactly as the dashboard did before workflows existed."""
    from app.integrations.whatsapp import get_whatsapp_service

    inquiry = await load_inquiry(db, execution)
    try:
        service = get_whatsapp_service()
    except Exception:  # noqa: BLE001 - a broken Twilio setup never blocks the workflow
        logger.exception("WhatsApp service could not be created")
        service = None
    return {"whatsapp": await inquiry_rules.notify_customer_confirmation(service, inquiry), "inquiry_id": str(inquiry.id)}


async def handle_notify_rejection(db: AsyncSession, execution: WorkflowExecution, params: dict[str, Any]) -> dict[str, Any]:
    """The customer is told the request was declined: queued as a `booking_rejected` message (the dashboard sent nothing before)."""
    inquiry = await load_inquiry(db, execution)
    if params.get("notes") and not inquiry.approval_notes:
        inquiry.approval_notes = str(params["notes"])
    if not inquiry.customer_phone:
        return {"status": "skipped", "reason": "no_phone"}
    event = await _queue(db, execution, "whatsapp_message", {
        "phone": inquiry.customer_phone, "template": "booking_rejected", "variables": {"reference": str(inquiry.id)[:8].upper()},
        "execution_id": str(execution.id), "inquiry_id": str(inquiry.id),
    })
    return {"outbox_event_id": str(event.id), "status": "queued"}


# ------------------------------------------------------------------ registry
Handler = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]


def _adapt(function: Callable[[AsyncSession, WorkflowExecution, dict[str, Any]], Awaitable[dict[str, Any]]]) -> Handler:
    async def handler(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
        return await function(ctx.db, ctx.execution, params)

    handler.__name__ = function.__name__
    return handler


ACTION_HANDLERS: dict[str, Handler] = {
    "send_whatsapp": _adapt(handle_send_whatsapp),
    "update_inquiry_status": _adapt(handle_update_inquiry_status),
    "create_task": _adapt(handle_create_task),
    "http_webhook": _adapt(handle_http_webhook),
    "create_calendar_event": _adapt(handle_create_calendar_event),
    "inquiry.create": _adapt(handle_inquiry_create),
    "notification.internal": _adapt(handle_notification_internal),
    "inquiry.notify_customer": _adapt(handle_notify_customer),
    "inquiry.notify_rejection": _adapt(handle_notify_rejection),
}

# Safe to run a second time after a crash: what they write is committed together with the step, so a step that did not complete
# left nothing behind. Only a handler that sends something from inside the step is not on this list.
IDEMPOTENT_ACTIONS = frozenset(ACTION_HANDLERS) - {"inquiry.notify_customer", "create_calendar_event"}  # a real calendar would get the event twice
