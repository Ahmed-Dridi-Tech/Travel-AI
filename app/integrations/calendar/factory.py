"""Which calendar the platform books in: CALENDAR_PROVIDER = log (default) | google."""

from app.core.config import get_settings
from app.integrations.calendar.base import CalendarProvider
from app.integrations.calendar.google_calendar import GoogleCalendarProvider
from app.integrations.calendar.log_provider import LogProvider

PROVIDERS: dict[str, type[CalendarProvider]] = {"log": LogProvider, "google": GoogleCalendarProvider}


def get_calendar_provider() -> CalendarProvider:
    """A provider for the CALENDAR_PROVIDER setting (read each time). ValueError for an unknown name."""
    name = (get_settings().calendar_provider or "log").strip().lower()
    provider = PROVIDERS.get(name)
    if provider is None:
        raise ValueError(f"Unknown CALENDAR_PROVIDER {name!r}: use one of {', '.join(sorted(PROVIDERS))}")
    return provider()
