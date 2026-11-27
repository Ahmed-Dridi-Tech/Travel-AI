"""What a calendar provider is: something that can book an event and offer free slots."""

from abc import ABC, abstractmethod
from datetime import date, datetime
from typing import Any


class CalendarProvider(ABC):
    @abstractmethod
    async def create_event(
        self, title: str, start_dt: datetime, end_dt: datetime, attendee_email: str | None = None, description: str | None = None
    ) -> dict[str, Any]:
        """Creates an event and returns it (at least `title`, `start_dt`, `end_dt`, `id`)."""

    @abstractmethod
    async def list_slots(self, date: date, duration_minutes: int) -> list[dict[str, Any]]:
        """Free slots of `duration_minutes` on `date`: [{"start": iso, "end": iso}, ...]."""

    @property
    @abstractmethod
    def provider_name(self) -> str: ...
