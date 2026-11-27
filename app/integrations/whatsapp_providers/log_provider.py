"""The default provider: nothing is sent, the message is written to the log (the phone number masked, the text itself left out)."""

import logging
from typing import Any

from app.integrations.whatsapp_providers.base import WhatsAppProvider

logger = logging.getLogger(__name__)


def _mask(phone: Any) -> str:
    text = str(phone or "")
    return f"***{text[-4:]}" if len(text) > 4 else "***"


class LogProvider(WhatsAppProvider):
    @property
    def provider_name(self) -> str:
        return "log"

    async def send_message(self, to_phone: str, body: str) -> dict[str, Any]:
        logger.info("WhatsApp (log provider) to %s: text message of %d characters", _mask(to_phone), len(body or ""))
        return {"status": "logged"}

    async def send_template(self, to_phone: str, template_name: str, variables: dict[str, Any]) -> dict[str, Any]:
        logger.info("WhatsApp (log provider) to %s: template=%s variables=%s", _mask(to_phone), template_name, variables)
        return {"status": "logged"}
