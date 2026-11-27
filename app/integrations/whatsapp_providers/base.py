"""What a WhatsApp provider is: something that can send a text and a template message to a phone number.

Providers raise `WhatsAppProviderError` when the message was not accepted. The outbox processor catches it and retries with a back-off (and
gives up after three attempts), so a provider never retries by itself.

Credentials never leave a provider: an error message carries the HTTP status and a short, scrubbed part of the answer, never a key."""

from abc import ABC, abstractmethod
from typing import Any

MAX_ERROR_BODY_CHARS = 300


class WhatsAppProviderError(RuntimeError):
    """The provider did not accept the message (not configured, unreachable, or refused with `status_code`)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def scrub(text: str, *secrets: str | None) -> str:
    """`text` cut to a short length, with every secret replaced: safe to put in an error message or a log line."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    text = " ".join(text.split())
    return text if len(text) <= MAX_ERROR_BODY_CHARS else text[: MAX_ERROR_BODY_CHARS - 1] + "…"


class WhatsAppProvider(ABC):
    @abstractmethod
    async def send_message(self, to_phone: str, body: str) -> dict[str, Any]:
        """Sends a plain-text WhatsApp message. Returns the provider's answer; raises WhatsAppProviderError."""

    @abstractmethod
    async def send_template(self, to_phone: str, template_name: str, variables: dict[str, Any]) -> dict[str, Any]:
        """Sends a template message. Returns the provider's answer; raises WhatsAppProviderError."""

    @property
    @abstractmethod
    def provider_name(self) -> str: ...
