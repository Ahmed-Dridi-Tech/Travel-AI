"""WhatsApp through Twilio's REST API (the sandbox is free; each customer must first send "join <word>" to the sandbox number).

Settings: TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_WHATSAPP_FROM (default: the Twilio sandbox number). The sandbox has no approved
templates, so `send_template` sends the template's text (templates.render_template) as a plain message."""

import logging
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.phone import normalize_phone
from app.integrations.whatsapp_providers.base import WhatsAppProvider, WhatsAppProviderError, scrub
from app.integrations.whatsapp_providers.templates import render_template

logger = logging.getLogger(__name__)

TWILIO_API = "https://api.twilio.com/2010-04-01"
TIMEOUT_SECONDS = 15


class TwilioProvider(WhatsAppProvider):
    def __init__(self) -> None:
        settings = get_settings()
        self._sid, self._token, self._from = settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_whatsapp_from

    @property
    def provider_name(self) -> str:
        return "twilio"

    async def send_message(self, to_phone: str, body: str) -> dict[str, Any]:
        if not self._sid or not self._token:
            raise WhatsAppProviderError("Twilio is not configured (set TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN)")
        phone = normalize_phone(to_phone)
        if phone is None:
            raise WhatsAppProviderError("The phone number is not valid")
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                response = await client.post(
                    f"{TWILIO_API}/Accounts/{self._sid}/Messages.json", auth=(self._sid, self._token),
                    data={"From": self._from, "To": f"whatsapp:{phone}", "Body": body},
                )
        except httpx.HTTPError as exc:
            raise WhatsAppProviderError(f"Twilio could not be reached ({type(exc).__name__})") from exc
        if response.status_code >= 400:
            raise WhatsAppProviderError(
                f"Twilio refused the message (HTTP {response.status_code}): {scrub(response.text, self._sid, self._token)}", response.status_code
            )
        return _json(response)

    async def send_template(self, to_phone: str, template_name: str, variables: dict[str, Any]) -> dict[str, Any]:
        return await self.send_message(to_phone, render_template(template_name, variables))


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {"data": data}
