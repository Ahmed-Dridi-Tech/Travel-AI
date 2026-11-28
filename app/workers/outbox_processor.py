"""Delivers what was written to the outbox: WhatsApp messages, workflow starts and delays, tasks, webhooks.

Every event is written in the same transaction as the change it follows, so nothing is lost if the process dies between "decided"
and "told". This worker polls for events that are due and hands each to its handler.

- One event at a time, in its own transaction: the row is selected FOR UPDATE SKIP LOCKED, so two workers never take the same event
  (the lock is held while the handler runs, which is why no "processing" status is needed), and an event already delivered is never
  selected again.
- Success: status delivered, delivered_at set. Failure: attempt_count + 1 and a retry after a back-off (30 s, 60 s); on the third
  failure the event is `failed` for good (last_error says why). An event whose `process_after` is in the future waits.
- Each pass also runs the workflow sweeper (workflow_engine.sweep_workflows): executions whose lease or retry time has passed are
  restarted and approvals whose time ran out are rejected."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.models import OutboxEvent
from app.database.models.base import utcnow
from app.services import workflow_engine as engine
from app.services.billing_service import UsageLimitExceeded

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3  # failures before an event is `failed` for good
BACKOFF_BASE_SECONDS = 30

Handler = Callable[[AsyncSession, OutboxEvent], Awaitable[None]]


def backoff_seconds(attempt_count: int) -> float:
    """Seconds to wait after the `attempt_count`-th failure: 30, 60, 120..."""
    return BACKOFF_BASE_SECONDS * 2 ** max(attempt_count - 1, 0)


class OutboxProcessor:
    """Polls the outbox every `poll_seconds` and delivers the events that are due."""

    def __init__(
        self, session_factory: Callable[[], Any] | None = None, *, poll_seconds: float | None = None, batch_size: int | None = None,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        settings = get_settings()
        self._factory = session_factory or engine._default_factory
        self.poll_seconds = settings.outbox_poll_seconds if poll_seconds is None else poll_seconds
        self.batch_size = settings.outbox_batch_size if batch_size is None else batch_size
        self._now = now
        self.handlers: dict[str, Handler] = {
            "whatsapp_message": self._send_whatsapp,
            "whatsapp.send": self._send_whatsapp,
            "task_created": self._handle_task,
            "http_webhook": self._handle_webhook,
            "notification.internal": self._handle_notification,
            "resume_workflow": self._resume_workflow,
            "workflow.start": self._start_workflow,
        }

    # ------------------------------------------------------------------ the loop
    async def run(self) -> None:
        """Main loop: deliver what is due, sweep the workflows, sleep. Ends only when cancelled; a pass that fails is logged and the
        next one tries again."""
        logger.info("Outbox processor started (every %.0f s)", self.poll_seconds)
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop must survive a database outage
                logger.exception("Outbox pass failed")
            await asyncio.sleep(self.poll_seconds)

    async def run_once(self) -> int:
        """One pass: up to `batch_size` due events, then the workflow sweep. Returns how many events were handled."""
        handled = await self.process_batch()
        await engine.sweep_workflows(self._factory)
        return handled

    async def process_batch(self) -> int:
        handled = 0
        while handled < self.batch_size:
            async with self._factory() as db:
                event = await self._take(db)
                if event is None:
                    await db.rollback()
                    break
                await self._deliver(db, event)
                await db.commit()  # status and attempt count are saved with the lock still held, then it is released
            handled += 1
        return handled

    async def _take(self, db: AsyncSession) -> OutboxEvent | None:
        """The oldest due pending event, locked; rows another worker holds are skipped."""
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending", OutboxEvent.process_after <= self._now())
            .order_by(OutboxEvent.process_after, OutboxEvent.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def _deliver(self, db: AsyncSession, event: OutboxEvent) -> None:
        handler = self.handlers.get(event.event_type)
        try:
            if handler is None:
                raise LookupError(f"no handler for event type {event.event_type!r}")
            await handler(db, event)
        except UsageLimitExceeded as exc:  # the plan is used up: waiting does not help, so no retries; the other events carry on
            event.attempt_count += 1
            event.status, event.last_error = "failed", "usage_limit_exceeded"
            logger.warning("WhatsApp limit exceeded for org %s, skipping event %s (%s)", event.organization_id, event.id, exc.event_type)
            return
        except Exception as exc:  # noqa: BLE001 - recorded on the event, retried or given up
            event.attempt_count += 1
            event.last_error = f"{type(exc).__name__}: {exc}"[:500]
            if event.attempt_count >= MAX_ATTEMPTS or handler is None:
                event.status = "failed"
                logger.error("Outbox event %s (%s) failed for good: %s", event.id, event.event_type, event.last_error)
            else:
                event.status = "pending"
                event.process_after = self._now() + timedelta(seconds=backoff_seconds(event.attempt_count))
                logger.warning("Outbox event %s (%s) failed, retry %d: %s", event.id, event.event_type, event.attempt_count, event.last_error)
            return
        event.status, event.delivered_at, event.last_error = "delivered", self._now(), None

    # ------------------------------------------------------------------ the handlers
    async def _send_whatsapp(self, db: AsyncSession, event: OutboxEvent) -> None:
        """Sends the message through the provider WHATSAPP_PROVIDER names (log | twilio | buzzbip). An event with a `body` is a plain text,
        otherwise it is the template `template` with `variables`. Any provider error (or an unknown provider) fails the event, which the
        loop above retries with a back-off and finally gives up on."""
        from app.integrations.whatsapp_providers import get_whatsapp_provider
        from app.services.billing_service import BillingService

        await BillingService.enforce_limit(db, event.organization_id, "whatsapp_message")  # UsageLimitExceeded: see _deliver
        payload = event.payload or {}
        phone = payload.get("phone")
        if not phone:
            raise ValueError("the WhatsApp event has no phone number")
        provider = get_whatsapp_provider()
        if payload.get("body"):
            await provider.send_message(str(phone), str(payload["body"]))
        else:
            await provider.send_template(str(phone), str(payload.get("template") or ""), payload.get("variables") or {})
        from app.services.usage_service import UsageService

        await UsageService.record(db, event.organization_id, "whatsapp_message", 1, metadata={"provider": provider.provider_name})  # delivered: now it counts

    async def _handle_task(self, db: AsyncSession, event: OutboxEvent) -> None:
        """A workflow's `create_task` step: makes the task in the event's own transaction, so the task and the event's `delivered` status
        are saved together (a retry never makes a second task)."""
        from app.services import task_service

        task = await task_service.create_task_from_workflow(db, event.organization_id, event.payload or {})
        logger.info("Task %s created for workflow event %s", task.id, event.id)

    async def _handle_webhook(self, db: AsyncSession, event: OutboxEvent) -> None:
        """Stub (Phase 5). No URL is called from here yet."""
        logger.info("Webhook event %s (stub, not called): %s", event.id, {k: v for k, v in (event.payload or {}).items() if k != "params"})

    async def _handle_notification(self, db: AsyncSession, event: OutboxEvent) -> None:
        logger.info("Internal notification: %s", (event.payload or {}).get("message"))

    async def _resume_workflow(self, db: AsyncSession, event: OutboxEvent) -> None:
        """A delay node's time has come. The engine works in a session of its own (it commits as it goes)."""
        payload = event.payload or {}
        execution_id = uuid.UUID(str(payload["execution_id"]))
        async with self._factory() as engine_db:
            await engine.workflow_engine.resume_after_delay(engine_db, execution_id, payload.get("node_id"))

    async def _start_workflow(self, db: AsyncSession, event: OutboxEvent) -> None:
        """An execution was created and its transaction committed: run it (a no-op when it was already started right after the commit)."""
        await engine.run_execution(uuid.UUID(str((event.payload or {})["execution_id"])), session_factory=self._factory)
