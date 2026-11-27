"""Google Calendar (a stub until Phase 6).

What the real integration will need, so it can be set up ahead of time:
1. In Google Cloud, create a project, enable the *Google Calendar API*, and create a **service account** (no OAuth consent screen is needed).
2. Create a JSON key for it and put the JSON (the whole text) in GOOGLE_SERVICE_ACCOUNT_JSON. Never commit it.
3. Share the target calendar with the service account's e-mail address ("Make changes to events") and put the calendar's id in GOOGLE_CALENDAR_ID.
4. Set CALENDAR_PROVIDER=google.
A service account cannot invite attendees without domain-wide delegation: Phase 6 decides between that and per-user OAuth2.

Until then every call raises NotImplementedError, loudly and with the way out."""

from datetime import date, datetime
from typing import Any

from app.core.config import get_settings
from app.integrations.calendar.base import CalendarProvider

NOT_READY = "Google Calendar integration coming in Phase 6 — set CALENDAR_PROVIDER=log to suppress this"


class GoogleCalendarProvider(CalendarProvider):
    def __init__(self) -> None:
        settings = get_settings()
        self._calendar_id = settings.google_calendar_id  # the service-account JSON is read only when the integration exists

    @property
    def provider_name(self) -> str:
        return "google"

    async def create_event(
        self, title: str, start_dt: datetime, end_dt: datetime, attendee_email: str | None = None, description: str | None = None
    ) -> dict[str, Any]:
        raise NotImplementedError(NOT_READY)

    async def list_slots(self, date: date, duration_minutes: int) -> list[dict[str, Any]]:
        raise NotImplementedError(NOT_READY)
