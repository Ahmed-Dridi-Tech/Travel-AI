"""WhatsApp through BuzzBip.

Settings: BUZZBIP_API_KEY (required), BUZZBIP_API_URL (default https://api.buzzbip.com/v1). Every call is `POST {BUZZBIP_API_URL}/messages` with
`Authorization: Bearer <key>`; a 4xx/5xx answer raises WhatsAppProviderError with the status and a short part of the answer. The key is never
written to a log, an exception message or a response.

Written against the request format of the brief; it has not been run against the real BuzzBip API yet (no key at the time of writing)."""

import logging
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.phone import normalize_phone
from app.integrations.whatsapp_providers.base import WhatsAppProvider, WhatsAppProviderError, scrub

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 15


class BuzzBipProvider(WhatsAppProvider):
    def __init__(self) -> None:
        settings = get_settings()
        self._key = (settings.buzzbip_api_key or "").strip()
        self._url = settings.buzzbip_api_url.rstrip("/")

    @property
    def provider_name(self) -> str:
        return "buzzbip"

    async def send_message(self, to_phone: str, body: str) -> dict[str, Any]:
        return await self._post({"to": self._phone(to_phone), "type": "text", "text": {"body": body}})

    async def send_template(self, to_phone: str, template_name: str, variables: dict[str, Any]) -> dict[str, Any]:
        return await self._post({"to": self._phone(to_phone), "type": "template", "template": {"name": template_name, "components": variables}})

    @staticmethod
    def _phone(to_phone: str) -> str:
        return normalize_phone(to_phone) or to_phone

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._key:
            raise WhatsAppProviderError("BuzzBip is not configured (set BUZZBIP_API_KEY)")
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(
                    f"{self._url}/messages", json=payload, headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
                )
        except httpx.HTTPError as exc:  # the exception text may carry the URL, never the headers: only its type is kept
            raise WhatsAppProviderError(f"BuzzBip could not be reached ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            raise WhatsAppProviderError(
                f"BuzzBip refused the message (HTTP {response.status_code}): {scrub(response.text, self._key)}", response.status_code
            )
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {"data": data}
