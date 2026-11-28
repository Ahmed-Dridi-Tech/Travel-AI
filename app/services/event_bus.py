"""Real-time push to the dashboard: an in-process publish / subscribe bus, one set of subscribers per organization.

A dashboard tab subscribes through GET /organizations/{org_id}/events/stream (Server-Sent Events); the inbox services publish what
happened (a conversation opened, a message arrived, a case assigned...). Publishing never blocks and never raises: a slow reader's full
queue just misses the event (the dashboard also polls, so nothing is lost for good).

In-process only: it works with ONE server process. With several instances (Phase 8: Redis pub/sub) an event reaches only the
subscribers connected to the instance that published it.
"""

import asyncio
import json
import logging
from asyncio import Queue
from collections import defaultdict
from collections.abc import AsyncGenerator
from typing import Any

logger = logging.getLogger(__name__)

QUEUE_SIZE = 100  # events a reader may fall behind by
MAX_SUBSCRIBERS_PER_ORG = 50  # open streams per organization (a tab is one): a bound on what one tenant can hold open
KEEPALIVE_SECONDS = 15.0  # an idle stream sends a comment this often, so proxies do not close it


class TooManySubscribers(Exception):
    """The organization already has MAX_SUBSCRIBERS_PER_ORG streams open."""


class EventBus:
    _subscribers: dict[str, list[Queue[str]]] = defaultdict(list)

    @classmethod
    def subscribe(cls, org_id: str) -> Queue[str]:
        org_id = str(org_id)
        if len(cls._subscribers[org_id]) >= MAX_SUBSCRIBERS_PER_ORG:
            raise TooManySubscribers(org_id)
        queue: Queue[str] = Queue(maxsize=QUEUE_SIZE)
        cls._subscribers[org_id].append(queue)
        return queue

    @classmethod
    def unsubscribe(cls, org_id: str, queue: Queue[str]) -> None:
        """Forgets a subscriber (one that is not there is fine) and the organization's entry once it has none."""
        org_id = str(org_id)
        try:
            cls._subscribers[org_id].remove(queue)
        except ValueError:
            pass
        if not cls._subscribers[org_id]:
            cls._subscribers.pop(org_id, None)

    @classmethod
    def subscriber_count(cls, org_id: str) -> int:
        return len(cls._subscribers.get(str(org_id), []))

    @classmethod
    async def publish(cls, org_id: str, event_type: str, payload: dict[str, Any]) -> None:
        """Hands the event to every subscriber of the organization (and to nobody else). Non-blocking: a subscriber whose queue is full
        misses this event. Never raises: a failed push must not undo what it announces."""
        try:
            event = json.dumps({"type": event_type, "data": payload}, default=str)
            for queue in list(cls._subscribers.get(str(org_id), [])):
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    logger.debug("Event %s dropped for a slow subscriber of organization %s", event_type, org_id)
        except Exception:  # noqa: BLE001
            logger.warning("Could not publish %s for organization %s", event_type, org_id, exc_info=True)

    @classmethod
    async def stream(cls, org_id: str) -> AsyncGenerator[str, None]:
        """The Server-Sent Events text of one subscriber: `data: <json>` blocks as events come, and a `: keepalive` comment whenever
        KEEPALIVE_SECONDS pass without one. The subscription ends (and is cleaned up) when the generator is closed: a client that left."""
        queue = cls.subscribe(org_id)
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_SECONDS)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield f"data: {event}\n\n"
        finally:
            cls.unsubscribe(org_id, queue)
