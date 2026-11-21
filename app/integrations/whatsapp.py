"""WhatsApp confirmations through Twilio (sandbox: free, but each customer must first send "join <word>" to the sandbox number)."""

import asyncio
import logging
from datetime import date
from functools import lru_cache
from typing import Any

from app.core.config import get_settings
from app.core.phone import mask_phone, normalize_phone

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 10
ACCEPTED_STATUSES = frozenset({"queued", "accepted", "sending", "sent", "delivered"})  # Twilio accepted the message for delivery

# Lines are skipped when the detail is unknown (no "?" placeholders in a customer-facing message).
_LABELS = {
    "fr": {"travelers": "voyageur(s)", "people": "personne(s)", "ref": "Réf"},
    "en": {"travelers": "traveler(s)", "people": "guest(s)", "ref": "Ref"},
    "ar": {"travelers": "مسافر", "people": "شخص", "ref": "المرجع"},
}
_TEXT = {
    "fr": {
        "flight": ("✈️ *Rihla Travel* — Confirmation", "Votre demande de vol a été confirmée !", "Notre conseiller vous contactera sous peu pour finaliser."),
        "hotel": ("🏨 *Rihla Travel* — Confirmation", "Votre demande d'hôtel a été confirmée !", "Notre équipe vous rappelle très prochainement."),
        "other": ("🧳 *Rihla Travel* — Confirmation", "Votre demande a été confirmée !", "Notre équipe vous contactera très prochainement."),
    },
    "en": {
        "flight": ("✈️ *Rihla Travel* — Confirmation", "Your flight request has been confirmed!", "Our advisor will contact you shortly."),
        "hotel": ("🏨 *Rihla Travel* — Confirmation", "Your hotel request has been confirmed!", "Our team will call you back very soon."),
        "other": ("🧳 *Rihla Travel* — Confirmation", "Your request has been confirmed!", "Our team will contact you very soon."),
    },
    "ar": {
        "flight": ("✈️ *Rihla Travel* — تأكيد", "تم تأكيد طلب الطيران الخاص بك!", "سيتصل بك مستشارنا قريباً لإتمام الحجز."),
        "hotel": ("🏨 *Rihla Travel* — تأكيد", "تم تأكيد طلب الفندق الخاص بك!", "سيتصل بك فريقنا قريباً."),
        "other": ("🧳 *Rihla Travel* — تأكيد", "تم تأكيد طلبك!", "سيتصل بك فريقنا قريباً."),
    },
}
_LANGUAGE_GROUP = {"fr": "fr", "tun_lat": "fr", "unknown": "fr", "en": "en", "ar": "ar", "tun_ar": "ar"}  # Tunisian Latin is answered in French


def _fmt_date(value: Any) -> str | None:
    if not value:
        return None
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    try:
        return date.fromisoformat(str(value)).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def build_message(inquiry_type: str, details: dict[str, Any], reference: str, language: str = "fr") -> str:
    """The confirmation text. `details` keys: origin, destination, departure_date, return_date, travelers.
    Internal approval notes are never part of it."""
    group = _LANGUAGE_GROUP.get(language, "fr")
    kind = inquiry_type if inquiry_type in ("flight", "hotel") else "other"
    title, headline, closing = _TEXT[group][kind]
    labels = _LABELS[group]
    lines = [title, "", headline]

    origin, destination = details.get("origin"), details.get("destination")
    if origin and destination:
        lines.append(f"📍 {origin} → {destination}")
    elif destination:
        lines.append(f"📍 {destination}")
    departure, back = _fmt_date(details.get("departure_date")), _fmt_date(details.get("return_date"))
    if departure and back:
        lines.append(f"📅 {departure} → {back}")
    elif departure:
        lines.append(f"📅 {departure}")
    if details.get("travelers"):
        lines.append(f"👥 {details['travelers']} {labels['people'] if kind == 'hotel' else labels['travelers']}")
    lines += [f"🔖 {labels['ref']} : {reference}", "", closing]
    return "\n".join(lines)


class WhatsAppService:
    """Sends the confirmation. Twilio's client is synchronous, so the call runs in a worker thread."""

    def __init__(self, account_sid: str, auth_token: str, from_number: str) -> None:
        from twilio.http.http_client import TwilioHttpClient
        from twilio.rest import Client

        self.client = Client(account_sid, auth_token, http_client=TwilioHttpClient(timeout=SEND_TIMEOUT_SECONDS))
        self.from_number = from_number if from_number.startswith("whatsapp:") else f"whatsapp:{from_number}"

    def _build_message(self, inquiry_type: str, details: dict[str, Any], reference: str, language: str) -> str:
        return build_message(inquiry_type, details, reference, language)

    async def send_confirmation(
        self, to_phone: str, inquiry_type: str, details: dict[str, Any], reference: str, language: str = "fr"
    ) -> bool:
        """True when Twilio accepted the message. Never raises: a failed notification must not break the caller."""
        phone = normalize_phone(to_phone)
        if phone is None:
            logger.warning("WhatsApp not sent: invalid phone number")
            return False
        body = self._build_message(inquiry_type, details, reference, language)
        try:
            message = await asyncio.to_thread(
                self.client.messages.create, from_=self.from_number, to=f"whatsapp:{phone}", body=body
            )
        except Exception as exc:  # noqa: BLE001 - Twilio raises its own hierarchy plus network errors
            logger.error("WhatsApp send to %s failed: %s", mask_phone(phone), type(exc).__name__)
            return False
        accepted = message.status in ACCEPTED_STATUSES
        logger.info("WhatsApp to %s: %s (%s)", mask_phone(phone), "accepted" if accepted else "not accepted", message.status)
        return accepted


@lru_cache(maxsize=1)
def get_whatsapp_service() -> WhatsAppService | None:
    """Shared service, or None when TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN are not configured."""
    settings = get_settings()
    if not (settings.twilio_account_sid and settings.twilio_auth_token):
        return None
    return WhatsAppService(settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_whatsapp_from)
