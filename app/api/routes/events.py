"""Real-time events for the dashboard (Server-Sent Events). Under /organizations/{org_id}: operators and above, as for the inbox the
events describe. The stream carries only the caller's own organization's events."""

import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import bearer_scheme, member_from_header_or_query_token
from app.database.session import get_db
from app.services.event_bus import MAX_SUBSCRIBERS_PER_ORG, EventBus

router = APIRouter(prefix="/organizations/{org_id}", tags=["events"])


@router.get("/events/stream")
async def stream_events(
    org_id: uuid.UUID,
    token: str | None = Query(default=None, description="the access token, for a browser EventSource (which cannot send headers)"),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """`text/event-stream`: one `data: {"type", "data"}` block per event (conversation.created, message.received, conversation.assigned,
    conversation.resolved, conversation.taken_over), and a `: keepalive` comment every 15 s. The token is read from the Authorization
    header first, else from `?token=`, and checked exactly like any other: a bad or expired token is a 401, a non-member 403, a viewer 403."""
    await member_from_header_or_query_token(db, org_id, credentials, token, min_role="operator")
    await db.commit()  # the check is done: give the database connection back now, not when the stream ends hours later
    if EventBus.subscriber_count(str(org_id)) >= MAX_SUBSCRIBERS_PER_ORG:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many open event streams for this organization")

    async def body() -> AsyncIterator[str]:
        yield ": connected\n\n"  # headers and a first byte at once, so the browser sees the stream open
        async with aclosing(EventBus.stream(str(org_id))) as events:
            async for chunk in events:
                yield chunk

    return StreamingResponse(
        body(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
