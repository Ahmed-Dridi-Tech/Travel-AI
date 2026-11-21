"""WhatsApp confirmation (Twilio mocked: no test sends a message) and phone number extraction."""

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.phone import extract_phone, mask_phone, normalize_phone
from app.integrations import whatsapp
from app.integrations.whatsapp import WhatsAppService, build_message, get_whatsapp_service
from app.nlp.entity_extractor import EntityExtractor

FLIGHT = {"origin": "Tunis", "destination": "Paris", "departure_date": date(2026, 12, 20), "travelers": 2}
HOTEL = {"destination": "Sousse", "departure_date": "2026-12-12", "return_date": "2026-12-22", "travelers": 3}


def test_message_template_french_flight() -> None:
    assert build_message("flight", FLIGHT, "1EB4DE12", "fr") == (
        "✈️ *Rihla Travel* — Confirmation\n\n"
        "Votre demande de vol a été confirmée !\n"
        "📍 Tunis → Paris\n"
        "📅 20/12/2026\n"
        "👥 2 voyageur(s)\n"
        "🔖 Réf : 1EB4DE12\n\n"
        "Notre conseiller vous contactera sous peu pour finaliser."
    )


def test_message_template_english_flight() -> None:
    text = build_message("flight", FLIGHT, "1EB4DE12", "en")
    assert "Your flight request has been confirmed!" in text and "📍 Tunis → Paris" in text
    assert "👥 2 traveler(s)" in text and "🔖 Ref : 1EB4DE12" in text and text.endswith("Our advisor will contact you shortly.")


def test_message_template_english_hotel() -> None:
    text = build_message("hotel", HOTEL, "AB12CD34", "en")
    assert text.startswith("🏨 *Rihla Travel* — Confirmation") and "Your hotel request has been confirmed!" in text
    assert "📍 Sousse" in text and "📅 12/12/2026 → 22/12/2026" in text and "👥 3 guest(s)" in text


@pytest.mark.parametrize(
    ("language", "needle"),
    [("tun_lat", "Votre demande de vol"), ("unknown", "Votre demande de vol"), ("de", "Votre demande de vol"),
     ("ar", "تم تأكيد طلب الطيران"), ("tun_ar", "تم تأكيد طلب الطيران")],
)
def test_language_groups(language: str, needle: str) -> None:
    assert needle in build_message("flight", FLIGHT, "X", language)  # Tunisian Latin is answered in French


def test_unknown_details_are_left_out_instead_of_question_marks() -> None:
    text = build_message("flight", {"destination": "Paris"}, "X", "fr")
    assert "?" not in text and "📅" not in text and "👥" not in text and "→" not in text and "📍 Paris" in text
    assert "📍" not in build_message("hotel", {}, "X", "fr")


def test_other_inquiry_types_get_a_generic_message() -> None:
    assert "Votre demande a été confirmée !" in build_message("package", {}, "X", "fr")


def test_internal_notes_never_reach_the_customer() -> None:
    assert "seat 14A" not in build_message("flight", {**FLIGHT, "approval_notes": "Confirmed TU752, seat 14A"}, "X", "fr")


def test_send_skipped_when_no_keys() -> None:
    assert get_whatsapp_service() is None  # the autouse fixture empties the Twilio variables


def test_service_exists_only_with_both_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    class Keys:
        twilio_account_sid, twilio_auth_token, twilio_whatsapp_from = "ACxxx", None, "whatsapp:+14155238886"

    monkeypatch.setattr(whatsapp, "get_settings", lambda: Keys())
    get_whatsapp_service.cache_clear()
    assert get_whatsapp_service() is None  # a SID without a token is not enough
    Keys.twilio_auth_token = "token"
    get_whatsapp_service.cache_clear()
    service = get_whatsapp_service()
    assert isinstance(service, WhatsAppService) and service.from_number == "whatsapp:+14155238886"
    get_whatsapp_service.cache_clear()


# ------------------------------------------------------------------ sending (fake Twilio client)
class FakeMessages:
    def __init__(self, status: str = "queued", error: Exception | None = None) -> None:
        self.status, self.error, self.calls = status, error, []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(status=self.status)


def service(messages: FakeMessages) -> WhatsAppService:
    svc = object.__new__(WhatsAppService)  # skip __init__: it builds the real Twilio client
    svc.client, svc.from_number = SimpleNamespace(messages=messages), "whatsapp:+14155238886"
    return svc


@pytest.mark.parametrize(
    ("status", "ok"), [("queued", True), ("sent", True), ("accepted", True), ("failed", False), ("undelivered", False)]
)
async def test_send_confirmation_result_follows_the_twilio_status(status: str, ok: bool) -> None:
    messages = FakeMessages(status)
    assert await service(messages).send_confirmation("+21699123456", "flight", FLIGHT, "1EB4DE12", "fr") is ok
    call = messages.calls[0]
    assert call["from_"] == "whatsapp:+14155238886" and call["to"] == "whatsapp:+21699123456"
    assert "Votre demande de vol a été confirmée" in call["body"] and "1EB4DE12" in call["body"]


async def test_send_normalises_the_number_and_rejects_garbage() -> None:
    messages = FakeMessages()
    assert await service(messages).send_confirmation("99 123 456", "hotel", HOTEL, "X", "en")
    assert messages.calls[0]["to"] == "whatsapp:+21699123456"
    assert not await service(messages).send_confirmation("12345", "hotel", HOTEL, "X", "en")
    assert len(messages.calls) == 1  # nothing was sent to the invalid number


async def test_send_failure_never_raises() -> None:
    failing = FakeMessages(error=RuntimeError("63015: not opted in"))
    assert await service(failing).send_confirmation("+21699123456", "flight", FLIGHT, "X") is False


# ------------------------------------------------------------------ phone numbers
def test_phone_extraction() -> None:
    assert extract_phone("mon numéro c'est 99123456")[0] == "+21699123456"


@pytest.mark.parametrize(
    "text",
    ["mon numéro c'est 99123456", "appelez-moi au +216 99 123 456", "00216 99.123.456", "mon tel : 99 123 456",
     "numéro 99 12 34 56", "رقمي 99123456", "whatsapp 71 123 456"],
)
def test_tunisian_formats_are_normalised(text: str) -> None:
    assert extract_phone(text)[0] in {"+21699123456", "+21671123456"}


def test_international_numbers_keep_their_country_code() -> None:
    assert extract_phone("my number is +33 6 12 34 56 78")[0] == "+33612345678"


@pytest.mark.parametrize(
    "text",
    ["vol le 2026-12-20 pour 2 personnes", "du 20.12.2026 au 27.12.2026", "le 20/12/2026", "budget 20 000 000 dinars",
     "50000000 TND", "hôtel 4 étoiles 1500 TND", "numéro 12345678", "tel +216 12 345 678", "vol Tunis Paris 3 personnes"],
)
def test_dates_amounts_and_invalid_numbers_are_not_phone_numbers(text: str) -> None:
    assert extract_phone(text) == (None, text)


def test_number_is_blanked_out_of_the_remaining_text() -> None:
    assert extract_phone("vol Tunis Paris, mon numéro c'est 99123456") == ("+21699123456", "vol Tunis Paris, mon numéro c'est")


@pytest.mark.parametrize(
    ("raw", "phone"),
    [("0021699123456", "+21699123456"), ("+216 99-123-456", "+21699123456"), ("(216) 99123456", None), ("99123456", "+21699123456"),
     ("12345", None), ("+0123456789", None), ("", None), ("+216 123", None)],
)
def test_normalize_phone(raw: str, phone: str | None) -> None:
    assert normalize_phone(raw) == phone


def test_mask_phone_hides_the_middle_digits() -> None:
    assert mask_phone("+21699123456") == "+216*****456" and mask_phone("123") == "***"


@pytest.fixture(scope="module")
def extractor() -> EntityExtractor:
    return EntityExtractor(today=date(2026, 10, 31))


def test_the_number_does_not_pollute_the_other_entities(extractor: EntityExtractor) -> None:
    r = extractor.extract("vol Tunis Paris, mon numéro c'est 99123456", intent="flight_inquiry")
    assert r.phone == "+21699123456"
    assert (r.origin, r.flight_destination, r.travelers, r.budget, r.dates) == ("tunis", "raw:Paris", None, None, [])


def test_extractor_reads_phone_and_the_rest_together(extractor: EntityExtractor) -> None:
    r = extractor.extract("hôtel à Sousse du 10 au 15 janvier pour 3 personnes, whatsapp +216 99 123 456", intent="hotel_inquiry")
    assert r.phone == "+21699123456" and r.travelers == 3 and r.destinations == ["sousse"] and len(r.dates) == 1


def test_no_phone_means_none(extractor: EntityExtractor) -> None:
    assert extractor.extract("vol Tunis Paris 20 décembre pour 2 personnes").phone is None
