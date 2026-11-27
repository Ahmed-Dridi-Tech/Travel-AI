"""The default calendar: nothing is booked anywhere. The call is logged and answered with a mock event, so a workflow that creates an event
runs end to end before a real calendar is connected."""

import logging
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from app.integrations.calendar.base import CalendarProvider

logger = logging.getLogger(__name__)

WORKDAY_START_HOUR = 9
WORKDAY_END_HOUR = 17


class LogProvider(CalendarProvider):
    @property
    def provider_name(self) -> str:
        return "log"

    async def create_event(
        self, title: str, start_dt: datetime, end_dt: datetime, attendee_email: str | None = None, description: str | None = None
    ) -> dict[str, Any]:
        logger.info("Calendar (log provider): event %r from %s to %s (attendee given: %s)", title, start_dt.isoformat(), end_dt.isoformat(), bool(attendee_email))
        return {
            "id": f"log-{uuid.uuid4().hex[:12]}", "status": "logged", "title": title, "start_dt": start_dt.isoformat(), "end_dt": end_dt.isoformat(),
            "attendee_email": attendee_email, "description": description,
        }

    async def list_slots(self, date: date, duration_minutes: int) -> list[dict[str, Any]]:
        """Every `duration_minutes` slot between 09:00 and 17:00 of that day (a mock: no real availability is read)."""
        duration = timedelta(minutes=max(duration_minutes, 5))
        cursor = datetime(date.year, date.month, date.day, WORKDAY_START_HOUR)
        end_of_day = datetime(date.year, date.month, date.day, WORKDAY_END_HOUR)
        slots: list[dict[str, Any]] = []
        while cursor + duration <= end_of_day:
            slots.append({"start": cursor.isoformat(), "end": (cursor + duration).isoformat()})
            cursor += duration
        logger.info("Calendar (log provider): %d mock slots on %s", len(slots), date.isoformat())
        return slots
