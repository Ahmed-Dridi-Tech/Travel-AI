"""Which WhatsApp provider the platform sends through: WHATSAPP_PROVIDER = log (default) | twilio | buzzbip."""

from app.core.config import get_settings
from app.integrations.whatsapp_providers.base import WhatsAppProvider
from app.integrations.whatsapp_providers.buzzbip_provider import BuzzBipProvider
from app.integrations.whatsapp_providers.log_provider import LogProvider
from app.integrations.whatsapp_providers.twilio_provider import TwilioProvider

PROVIDERS: dict[str, type[WhatsAppProvider]] = {"log": LogProvider, "twilio": TwilioProvider, "buzzbip": BuzzBipProvider}


def get_whatsapp_provider() -> WhatsAppProvider:
    """A provider for the WHATSAPP_PROVIDER setting (read each time, so a change of environment applies at once). ValueError for an unknown name."""
    name = (get_settings().whatsapp_provider or "log").strip().lower()
    provider = PROVIDERS.get(name)
    if provider is None:
        raise ValueError(f"Unknown WHATSAPP_PROVIDER {name!r}: use one of {', '.join(sorted(PROVIDERS))}")
    return provider()
