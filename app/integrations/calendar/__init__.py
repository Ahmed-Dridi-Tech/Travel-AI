"""Calendar providers behind one interface (log, Google) and the factory that picks one."""

from app.integrations.calendar.base import CalendarProvider
from app.integrations.calendar.factory import get_calendar_provider

__all__ = ["CalendarProvider", "get_calendar_provider"]
