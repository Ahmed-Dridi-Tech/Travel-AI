"""Tools the agent may call. Each tool returns real data (API or local DB) or an explicit failure."""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.faq import find_faq, list_topics
from app.core.constants import DEMO_ORG_ID
from app.agent.contact import ContactInfo
from app.agent.hotels import first_city, offer_recommendation, offer_summary
from app.database.models import InquiryStatusEnum, InquiryTypeEnum
from app.database.repositories import destination_repo, inquiry_repo
from app.integrations.amadeus import AmadeusService, fold_name, get_amadeus_service, iata_code
from app.integrations.exchange import ExchangeService, get_exchange_service
from app.integrations.tripadvisor import get_tripadvisor_service
from app.integrations.weather import CityNotFoundError, WeatherService, get_weather_service
from app.nlp.entity_extractor import EntityResult

logger = logging.getLogger(__name__)

DEMO_NOTE = "demo_data_no_api_key"
FORECAST_PERIODS = frozenset({"tomorrow", "day_after_tomorrow", "this_week", "this_weekend"})  # inside the 5-day forecast
DEMO_EUR_TND_RATE = 3.35
MAX_COMPARED = 2  # destinations compared in one reply; keeps the tool data inside the prompt budget

INTENT_TO_TOOL: dict[str, str | None] = {
    "weather": "get_weather",
    "currency": "get_exchange_rate",
    "destination": "get_destination_info",
    "flight_inquiry": "submit_flight_inquiry",
    "hotel_inquiry": "submit_hotel_inquiry",
    "travel_faq": "get_faq_answer",
    "smalltalk": None,
    "out_of_domain": None,
}


# ------------------------------------------------------------------ the tool catalogue
SIDE_EFFECTS = ("none", "read", "write", "external")  # nothing / reads our database / writes our database / calls another service


@dataclass(frozen=True)
class ToolDefinition:
    """What a tool is, declared once: an agent version enables tools by `name`, the API lists them, the registry enforces them."""

    name: str  # the name used in an agent's tool_config
    description: str  # human-readable
    intent_triggers: tuple[str, ...]  # the NLP intents that run it
    input_schema: dict[str, str]  # the entities it reads; "?" marks an optional one
    side_effect: str  # none | read | write | external
    requires_auth: bool  # does it need an organization API key of its own (a connector)? No tool does yet
    timeout_seconds: int  # a tool that overruns answers "timeout" instead of freezing the conversation (writes are never cut short)


TOOL_REGISTRY: dict[str, ToolDefinition] = {
    "weather": ToolDefinition(
        name="weather", description="Current weather and a five-day forecast for a destination",
        intent_triggers=("weather",), input_schema={"city": "string", "dates": "date[]?"},
        side_effect="external", requires_auth=False, timeout_seconds=10,
    ),
    "exchange_rate": ToolDefinition(
        name="exchange_rate", description="Exchange rate between two currencies (TND, EUR, USD, GBP, CHF...)",
        intent_triggers=("currency",), input_schema={"currencies": "string[]", "amount": "number?"},
        side_effect="external", requires_auth=False, timeout_seconds=10,
    ),
    "destination_info": ToolDefinition(
        name="destination_info", description="Facts about a destination from the organization's catalogue (and the shared one)",
        intent_triggers=("destination",), input_schema={"destinations": "string[]"},
        side_effect="read", requires_auth=False, timeout_seconds=5,
    ),
    "hotel_search": ToolDefinition(
        name="hotel_search", description="Searches priced hotel offers for a stay and lets the customer pick one",
        intent_triggers=("hotel_inquiry",), input_schema={"city": "string", "dates": "date[]", "travelers": "integer", "budget": "string?"},
        side_effect="external", requires_auth=False, timeout_seconds=45,
    ),
    "flight_inquiry": ToolDefinition(
        name="flight_inquiry", description="Searches flights for a route and date and records the request for an advisor",
        intent_triggers=("flight_inquiry",), input_schema={"origin": "string", "destination": "string", "dates": "date[]", "travelers": "integer"},
        side_effect="write", requires_auth=False, timeout_seconds=30,
    ),
    "faq": ToolDefinition(
        name="faq", description="Answers frequently asked travel questions (visas, documents, customs, health...)",
        intent_triggers=("travel_faq",), input_schema={"message": "string"},
        side_effect="none", requires_auth=False, timeout_seconds=2,
    ),
    "appointment_booking": ToolDefinition(
        name="appointment_booking", description="Records an appointment request (name, phone, reason, availability) for the clinic to confirm",
        intent_triggers=("appointment", "rendez_vous", "consultation", "reserver"),
        input_schema={"patient_name": "string", "patient_phone": "string", "reason": "string", "preferred_date": "date?", "preferred_time": "string?"},
        side_effect="write", requires_auth=False, timeout_seconds=15,
    ),
    "clinic_info": ToolDefinition(
        name="clinic_info", description="The clinic's address, phone, opening hours and specialties",
        intent_triggers=("clinic_info", "horaires", "adresse", "contact_clinic"), input_schema={"language": "string?"},
        side_effect="none", requires_auth=False, timeout_seconds=2,
    ),
    "symptom_triage": ToolDefinition(
        name="symptom_triage", description="How urgent described symptoms look (keywords only, never a diagnosis; always with a disclaimer)",
        intent_triggers=("symptom_triage", "symptomes", "malade", "douleur"), input_schema={"symptoms": "string", "duration": "string?", "age": "integer?"},
        side_effect="none", requires_auth=False, timeout_seconds=2,
    ),
    "emergency_numbers": ToolDefinition(
        name="emergency_numbers", description="The Tunisian emergency numbers (SAMU 190, police 197, fire brigade 198, National Guard 193)",
        intent_triggers=("emergency_numbers", "urgence", "emergency", "secours"), input_schema={"language": "string?"},
        side_effect="none", requires_auth=False, timeout_seconds=2,
    ),
    "create_inquiry": ToolDefinition(
        name="create_inquiry", description="Records the customer's request (with name, phone and callback time) for a human to approve",
        intent_triggers=(), input_schema={"inquiry_type": "string", "details": "object", "contact": "object"},
        side_effect="write", requires_auth=False, timeout_seconds=15,
    ),
}

HEALTHCARE_TOOLS = frozenset({"appointment_booking", "clinic_info", "symptom_triage", "emergency_numbers"})  # the tools of the healthcare pack

# The healthcare pack's intents come from its keyword router (app/industry_packs/healthcare/routing.py), not from the travel classifier. Every
# trigger of its tools ("appointment", "rendez_vous", "douleur", ...) is an intent that runs the tool's handler.
_HEALTHCARE_HANDLERS = {
    "appointment_booking": "book_appointment", "symptom_triage": "triage_symptoms", "clinic_info": "get_clinic_info", "emergency_numbers": "get_emergency_numbers",
}
for _tool, _handler in _HEALTHCARE_HANDLERS.items():
    for _trigger in TOOL_REGISTRY[_tool].intent_triggers:
        INTENT_TO_TOOL[_trigger] = _handler

# intent -> the tool that answers it (what execute() consults to decide whether an agent may run it)
TOOL_FOR_INTENT: dict[str, str] = {intent: tool.name for tool in TOOL_REGISTRY.values() for intent in tool.intent_triggers}


def get_enabled_tools(tool_config: dict[str, Any] | None) -> dict[str, ToolDefinition]:
    """The tools an agent version may use. An empty or missing `enabled_tools` enables every tool (how agents behaved before
    tools were configurable); unknown names are ignored."""
    config = tool_config or {}
    enabled = config.get("enabled_tools") or list(TOOL_REGISTRY)
    return {name: tool for name, tool in TOOL_REGISTRY.items() if name in enabled}


@dataclass
class ToolResult:
    """Outcome of one tool call; `data` is what the LLM is allowed to talk about."""

    success: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    tool_name: str = "none"
    execution_time_ms: float = 0.0
    state: dict[str, Any] = field(default_factory=dict)  # kept in the session by the orchestrator, never shown to the LLM


@lru_cache(maxsize=1)
def _coordinates() -> dict[str, tuple[float, float]]:
    """slug -> (lat, lon) from the gazetteer; weather is queried by coordinates for catalogue places."""
    path = Path(__file__).resolve().parents[2] / "data" / "destinations_gazetteer.json"
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["destinations"]
    except (OSError, ValueError, KeyError):
        logger.warning("Gazetteer coordinates unavailable; weather falls back to name queries")
        return {}
    return {e["slug"]: (e["lat"], e["lon"]) for e in entries if "lat" in e and "lon" in e}


@lru_cache(maxsize=1)
def _international_catalogue() -> tuple[dict[str, str], frozenset[str]]:
    """(folded name or display -> slug, slugs) of the international places carried in the catalogue.
    The NLP reports them as "raw:<Display>"; this maps them back to their destination record."""
    path = Path(__file__).resolve().parents[2] / "data" / "destinations_gazetteer.json"
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["destinations"]
    except (OSError, ValueError, KeyError):
        return {}, frozenset()
    carried = [e for e in entries if e.get("tunisian", True) is False and "region" in e]  # recognition-only places have no record
    aliases = {fold_name(n): e["slug"] for e in carried for n in (*e["names"], e.get("display") or e["names"][0])}
    return aliases, frozenset(e["slug"] for e in carried)


def resolve_destination(key: str) -> str | None:
    """Catalogue slug for an entity key: slugs as-is, "raw:Rome" -> "rome" when Rome is carried, else None."""
    if not key.startswith("raw:"):
        return key
    return _international_catalogue()[0].get(fold_name(key))


def _clean(name: str) -> str:
    return name.removeprefix("raw:").replace("-", " ").title()


def _agent_summary(
    is_flight: bool, destination: str | None, departure: date | None, return_date: date | None,
    travelers: int | None, budget: str | None, contact: ContactInfo | None = None,
) -> str:
    """What the agent collected, for the human who approves: only facts from the conversation, gaps stated as such."""
    place = destination or "(destination à préciser)"
    what = f"un vol {place}" if is_flight else f"un hôtel à {place}" if destination else f"un hôtel {place}"
    if departure and return_date:
        dates = f"{departure.isoformat()}–{return_date.isoformat()}"
    else:
        dates = departure.isoformat() if departure else "dates à préciser"
    pax = f"{travelers} pers." if travelers else "voyageurs à préciser"
    text = f"Client demande {what}, {dates}, {pax}, budget : {budget or 'non précisé'}"
    return text + (f"\n{contact.summary_line()}" if contact else "")


async def _start_workflow(db: Any, org_id: uuid.UUID, inquiry: Any, intent: str, extra: dict[str, Any] | None = None) -> None:
    """A recorded inquiry starts the organization's `inquiry_created` workflow, if it has one. Safe to call anywhere: it does nothing
    for an organization without a workflow, and a failure (logged) never touches the inquiry (the attempt runs in a savepoint)."""
    if not hasattr(db, "begin_nested"):  # a test double instead of a session
        return
    try:
        from app.services.workflow_engine import workflow_engine

        payload = {
            "inquiry_id": str(inquiry.id), "customer_phone": getattr(inquiry, "customer_phone", None), "intent": intent,
            "customer_name": getattr(inquiry, "customer_name", None), "callback_time": getattr(inquiry, "callback_time", None), **(extra or {}),
        }
        async with db.begin_nested():
            await workflow_engine.trigger_workflow(db, org_id, "inquiry_created", payload, f"inquiry_created:{inquiry.id}", inquiry.id)
    except Exception as exc:  # noqa: BLE001 - the customer's request is recorded whatever happens to the workflow
        if type(exc).__name__ == "WorkflowLimitError":
            logger.warning("Inquiry %s recorded without its workflow: %s", inquiry.id, exc)
        else:
            logger.exception("Could not start the inquiry workflow")


async def _open_inbox_conversation(db: Any, org_id: uuid.UUID, inquiry: Any) -> None:
    """A recorded inquiry gets its inbox conversation (customer details, the chat so far). Like the workflow, it never costs the
    customer's request: it runs in a savepoint and a failure is only logged."""
    if not hasattr(db, "begin_nested"):  # a test double instead of a session
        return
    try:
        from app.services import conversation_service

        async with db.begin_nested():
            await conversation_service.get_or_create_conversation(db, org_id, inquiry.id)
    except Exception:  # noqa: BLE001
        logger.exception("Could not open the inbox conversation")


def _need_contact(contact: ContactInfo, tool_name: str, inquiry_type: str, pending: dict[str, Any]) -> ToolResult:
    """The request is complete but nobody to call back yet: ask for the first missing detail, keep the request meanwhile."""
    missing = contact.missing()
    return ToolResult(
        True, {"inquiry_type": inquiry_type, "status": "need_contact", "missing_field": missing[0], "missing_fields": missing},
        tool_name=tool_name, state={"pending_contact": pending},
    )


def _recommendation(flight_data: dict[str, Any], travelers: int | None) -> str | None:
    """The cheapest real Amadeus option, e.g. "TU752 (TUNISAIR) · 07:30→10:45 · 850 TND"; None without a flight search."""
    options = flight_data.get("flight_options")
    if not options:
        return None
    best = min(options, key=lambda o: o["price"])
    text = f"{best['flight']} ({best['airline']}) · {best['departure']}→{best['arrival']} · {best['price']} {best['currency']}"
    return text + (f" au total pour {travelers} pers." if travelers and travelers > 1 else "")


def _budget_in_dinars(entities: EntityResult) -> float | None:
    """The customer's budget as a number of dinars, or None (no budget, a qualitative one like "pas cher", or another currency)."""
    text = entities.budget or ""
    in_dinars = "TND" in entities.currencies or bool(re.search(r"(tnd|dt|dinars?)", text.lower()))
    return _parse_amount(text) if in_dinars else None


def _parse_amount(text: str | None) -> float | None:
    if not text:
        return None
    match = re.search(r"\d[\d\s.,]*", text)
    if not match:
        return None
    raw = match.group().strip().replace(" ", "")
    if "," in raw and "." not in raw:
        raw = raw.replace(",", ".") if re.search(r",\d{1,2}$", raw) else raw.replace(",", "")
    else:
        raw = raw.replace(",", "")
    try:
        return float(raw)
    except ValueError:
        return None


class ToolRegistry:
    """Maps intents to tools. Services are injected as providers so tests can swap them."""

    def __init__(
        self,
        weather_provider: Callable[[], WeatherService | None] = get_weather_service,
        exchange_provider: Callable[[], ExchangeService | None] = get_exchange_service,
        destinations: Any = destination_repo,
        inquiries: Any = inquiry_repo,
        flight_provider: Callable[[], AmadeusService | None] = get_amadeus_service,
        hotel_provider: Callable[[], Any] = get_tripadvisor_service,  # any source with search_hotels (TripAdvisor today)
    ) -> None:
        self._weather_provider = weather_provider
        self._exchange_provider = exchange_provider
        self._flight_provider = flight_provider
        self._hotel_provider = hotel_provider
        self._destinations = destinations
        self._inquiries = inquiries

    async def execute(
        self,
        intent: str,
        entities: EntityResult,
        conversation_id: str,
        db: AsyncSession | None = None,
        *,
        message: str = "",
        language: str = "fr",
        contact: ContactInfo | None = None,
        resume: dict[str, Any] | None = None,
        org_id: uuid.UUID = DEMO_ORG_ID,
        enabled_tools: frozenset[str] | None = None,
    ) -> ToolResult:
        """Run the tool mapped to `intent`. Never raises: failures become ToolResult(success=False).
        `contact`: when given, flight/hotel requests are only recorded once name, phone and callback time are all known
        (otherwise the result is status "need_contact"); `resume`: the searches already made, when that request is continued.
        `enabled_tools`: the tool names (TOOL_REGISTRY) an agent version allows; None = all of them."""
        tool = INTENT_TO_TOOL.get(intent)
        if tool is None:
            return ToolResult(success=True, data={}, tool_name="none")
        definition = TOOL_REGISTRY.get(TOOL_FOR_INTENT.get(intent, ""))
        if enabled_tools is not None and definition is not None and definition.name not in enabled_tools:
            return ToolResult(False, error=f"tool_disabled:{definition.name}", tool_name=tool)
        started = time.perf_counter()
        try:
            result = await self._dispatch(tool, definition, intent, entities, conversation_id, db, message, language, contact, resume, org_id, enabled_tools)
        except asyncio.TimeoutError:
            logger.warning("Tool %s timed out after %s s", tool, definition.timeout_seconds if definition else "?")
            result = ToolResult(False, error="timeout", tool_name=tool)
        except Exception as exc:  # noqa: BLE001 - a tool failure must never break the conversation
            logger.exception("Tool %s failed", tool)
            result = ToolResult(False, error=f"{type(exc).__name__}: {exc}", tool_name=tool)
        result.execution_time_ms = (time.perf_counter() - started) * 1000
        return result

    async def _dispatch(
        self, tool: str, definition: ToolDefinition | None, intent: str, entities: EntityResult, conversation_id: str, db: AsyncSession | None,
        message: str, language: str, contact: ContactInfo | None, resume: dict[str, Any] | None, org_id: uuid.UUID,
        enabled_tools: frozenset[str] | None,
    ) -> ToolResult:
        """Runs the handler of `tool`, cut off after the definition's timeout (never a tool that writes: half a write is worse than a slow one)."""
        timeout = definition.timeout_seconds if definition is not None and definition.side_effect != "write" else None
        return await asyncio.wait_for(self._handler(tool, entities, conversation_id, db, message, language, contact, resume, org_id, enabled_tools), timeout)

    async def _handler(
        self, tool: str, entities: EntityResult, conversation_id: str, db: AsyncSession | None, message: str, language: str,
        contact: ContactInfo | None, resume: dict[str, Any] | None, org_id: uuid.UUID, enabled_tools: frozenset[str] | None,
    ) -> ToolResult:
        if tool == "get_weather":
            result = await self._get_weather(entities, language)
        elif tool == "get_exchange_rate":
            result = await self._get_exchange_rate(entities)
        elif tool == "get_destination_info":
            result = await self._get_destination_info(entities, db, language, org_id)
        elif tool == "submit_flight_inquiry":
            result = await self._submit_inquiry(InquiryTypeEnum.FLIGHT, tool, entities, conversation_id, db, message, language, contact, resume, org_id, enabled_tools)
        elif tool == "submit_hotel_inquiry":
            result = await self._submit_inquiry(InquiryTypeEnum.HOTEL, tool, entities, conversation_id, db, message, language, contact, resume, org_id, enabled_tools)
        elif tool == "book_appointment":
            result = await self._book_appointment(entities, conversation_id, db, message, language, contact, resume, org_id, enabled_tools)
        elif tool in ("triage_symptoms", "get_emergency_numbers", "get_clinic_info"):
            result = await self._healthcare_answer(tool, message, language, db, org_id)
        else:
            result = self._get_faq_answer(message)
        return result

    # ------------------------------------------------------------------ healthcare pack
    async def _healthcare_answer(self, tool: str, message: str, language: str, db: Any = None, org_id: uuid.UUID | None = None) -> ToolResult:
        """Triage, emergency numbers, clinic details: answered by fixed texts (`direct_reply`), never by the language model."""
        from app.industry_packs.healthcare import messages, tools as healthcare  # noqa: PLC0415

        context: dict[str, Any] = {"language": language}
        if tool == "get_clinic_info" and db is not None and org_id is not None and hasattr(db, "begin_nested"):
            from app.services import clinic_service  # noqa: PLC0415

            try:
                context["clinic"] = await clinic_service.get_clinic_fields(db, org_id)  # this organization's details, and only its own
            except Exception:  # noqa: BLE001 - the environment fallback still answers
                logger.exception("Could not read the clinic details")
        if tool == "triage_symptoms":
            data = await healthcare.triage_symptoms({"symptoms": message, "duration": "", "age": None}, context)
            reply = data["message"]  # already ends with the disclaimer
        elif tool == "get_emergency_numbers":
            data = await healthcare.get_emergency_numbers({}, context)
            reply = messages.emergency_numbers_message(language)
        else:
            data = await healthcare.get_clinic_info({}, context)
            reply = messages.clinic_message(data, language)
        return ToolResult(True, {**data, "direct_reply": reply}, tool_name=tool)

    async def _book_appointment(
        self, entities: EntityResult, conversation_id: str, db: AsyncSession | None, message: str, language: str, contact: ContactInfo | None,
        resume: dict[str, Any] | None, org_id: uuid.UUID, enabled_tools: frozenset[str] | None,
    ) -> ToolResult:
        """An appointment request: like a flight or hotel request it waits for the patient's name, phone and preferred time (one question at a
        time), then is recorded for the clinic to confirm. The patient's reason is the message that asked for the appointment."""
        from app.industry_packs.healthcare import tools as healthcare  # noqa: PLC0415

        name = "book_appointment"
        if db is None:
            return ToolResult(False, error="no_database", tool_name=name)
        if enabled_tools is not None and "create_inquiry" not in enabled_tools:
            return ToolResult(False, error="tool_disabled:create_inquiry", tool_name=name)
        if resume is None and contact is not None and contact.missing():
            return _need_contact(contact, name, "appointment", {"kind": "appointment", "extras": {}})
        params = {
            "patient_name": contact.name if contact else None, "patient_phone": (contact.phone if contact else None) or entities.phone,
            "reason": message, "preferred_date": entities.dates[0].normalized if entities.dates else None,
            "preferred_time": contact.callback_time if contact else None,
        }
        data = await healthcare.book_appointment(
            params, {"db": db, "org_id": org_id, "conversation_id": conversation_id, "language": language, "inquiries": self._inquiries}
        )
        if data.get("status") == "need_details":
            return ToolResult(False, error="no_reason", tool_name=name)
        return ToolResult(True, {**data, "direct_reply": data["message"]}, tool_name=name)

    # ------------------------------------------------------------------ weather
    async def _get_weather(self, entities: EntityResult, language: str = "fr") -> ToolResult:
        name = "get_weather"
        if not entities.destinations:
            return ToolResult(False, error="no_destination", tool_name=name)
        target = entities.destinations[0]
        label = _clean(target)
        city = label if target.startswith("raw:") else f"{label},TN"
        wants_forecast = any(d.normalized in FORECAST_PERIODS for d in entities.dates)
        period = [d.raw for d in entities.dates if d.normalized != "today" and d.normalized not in FORECAST_PERIODS]
        lat, lon = _coordinates().get(resolve_destination(target) or target, (None, None))
        owm_lang = {"en": "en", "ar": "ar", "tun_ar": "ar"}.get(language, "fr")  # descriptions in the customer's language
        service = self._weather_provider()
        if service is None:
            data: dict[str, Any] = {
                "requested_destination": label, "city": label, "country": "TN",
                "temperature_c": 22.0, "feels_like_c": 21.0, "humidity_percent": 60,
                "description": "ciel dégagé", "wind_speed_ms": 3.0, "note": DEMO_NOTE,
            }
        else:
            try:
                weather = await service.get_current_weather(city, lat=lat, lon=lon, lang=owm_lang)
            except CityNotFoundError:
                return ToolResult(False, error=f"city_not_found:{label}", tool_name=name)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(False, error=f"weather_unavailable:{exc}", tool_name=name)
            data = {**weather.to_dict(), "requested_destination": label}
            if wants_forecast:
                try:
                    forecast = await service.get_forecast(city, days=5, lat=lat, lon=lon, lang=owm_lang)
                    data["forecast"] = [
                        {"date": d.date, "temp_min_c": d.temp_min_c, "temp_max_c": d.temp_max_c, "description": d.description}
                        for d in forecast.days
                    ]
                except Exception:  # noqa: BLE001 - current conditions are still worth answering with
                    logger.warning("Forecast unavailable for %s", label)
                    period.append("période demandée")
        if period:
            data["period_note"] = ", ".join(period)  # current conditions only, flagged for the LLM
        return ToolResult(True, data, tool_name=name)

    # ------------------------------------------------------------------ exchange
    async def _get_exchange_rate(self, entities: EntityResult) -> ToolResult:
        name = "get_exchange_rate"
        codes = entities.currencies
        if len(codes) >= 2:
            src, dst = codes[0], codes[1]
        elif len(codes) == 1 and codes[0] != "TND":
            src, dst = codes[0], "TND"
        elif len(codes) == 1:
            src, dst = "TND", "EUR"
        else:
            src, dst = "EUR", "TND"
        amount = _parse_amount(entities.budget) if entities.budget and entities.currencies else None
        service = self._exchange_provider()
        if service is None:
            if {src, dst} != {"EUR", "TND"}:
                return ToolResult(False, error="demo_mode_supports_only_eur_tnd", tool_name=name)
            rate = DEMO_EUR_TND_RATE if src == "EUR" else 1 / DEMO_EUR_TND_RATE
            data: dict[str, Any] = {"from": src, "to": dst, "rate": rate, "note": DEMO_NOTE}
        else:
            try:
                result = await service.get_rate(src, dst)
            except Exception as exc:  # noqa: BLE001
                return ToolResult(False, error=f"exchange_unavailable:{exc}", tool_name=name)
            data = {"from": src, "to": dst, "rate": result.rate, "last_updated": result.last_updated.isoformat()}
        if amount is not None:
            data["amount"] = amount
            data["converted"] = round(amount * data["rate"], 2)  # computed here, never by the LLM
        return ToolResult(True, data, tool_name=name)

    # ------------------------------------------------------------------ destinations
    async def _get_destination_info(
        self, entities: EntityResult, db: AsyncSession | None, language: str = "fr", org_id: uuid.UUID = DEMO_ORG_ID
    ) -> ToolResult:
        name = "get_destination_info"
        if db is None:
            return ToolResult(False, error="no_database", tool_name=name)
        slugs = [slug for slug in (resolve_destination(d) for d in entities.destinations) if slug]
        if not slugs:
            if entities.destinations:  # a place we do not carry
                return ToolResult(False, error=f"destination_not_in_catalogue:{_clean(entities.destinations[0])}", tool_name=name)
            top = (await self._destinations.get_all_active(db, org_id))[:3]
            if not top:
                return ToolResult(False, error="catalogue_empty", tool_name=name)
            return ToolResult(True, {"suggestions": [{"name": d.name_fr, "region": d.region, "tags": d.tags} for d in top]}, tool_name=name)
        if len(slugs) >= 2:  # "laquelle pour une famille ?": hand the LLM every compared place, not just the first
            found = [d for d in [await self._destinations.get_by_slug(db, s, org_id) for s in slugs[:MAX_COMPARED]] if d and d.active]
            if len(found) >= 2:
                brief = [  # no long descriptions: both places must fit in the prompt's tool-data limit
                    {k: v for k, v in self._destination_data(d, entities, language).items() if k not in ("description", "name_ar")}
                    for d in found
                ]
                return ToolResult(True, {"compare": brief}, tool_name=name)
        dest = await self._destinations.get_by_slug(db, slugs[0], org_id)
        if dest is None or not dest.active:
            return ToolResult(False, error=f"destination_not_in_catalogue:{_clean(slugs[0])}", tool_name=name)
        return ToolResult(True, self._destination_data(dest, entities, language), tool_name=name)

    @staticmethod
    def _destination_data(dest: Any, entities: EntityResult, language: str) -> dict[str, Any]:
        data: dict[str, Any] = {
            "slug": dest.slug, "name": dest.name_fr, "name_ar": dest.name_ar, "region": dest.region,
            "tags": list(dest.tags), "best_months": list(dest.best_months),
            "avg_budget_tnd": dest.avg_budget_tnd,
            "budget_basis": (
                "estimation indicative par personne, vol depuis Tunis + hôtel pour 7 nuits"
                if dest.slug in _international_catalogue()[1]
                else "estimation indicative, 3 nuits pour 2 personnes"
            ),
        }
        description = (dest.description_en if language == "en" else None) or dest.description_fr
        if description:
            data["description"] = description
        months = [d.month for d in entities.dates if d.month]
        if months:
            data["requested_months"] = months
            data["requested_month_is_recommended"] = all(m in dest.best_months for m in months)
        return data

    # ------------------------------------------------------------------ inquiries
    async def _submit_inquiry(
        self,
        kind: InquiryTypeEnum,
        tool_name: str,
        entities: EntityResult,
        conversation_id: str,
        db: AsyncSession | None,
        message: str,
        language: str,
        contact: ContactInfo | None = None,
        resume: dict[str, Any] | None = None,
        org_id: uuid.UUID = DEMO_ORG_ID,
        enabled_tools: frozenset[str] | None = None,
    ) -> ToolResult:
        if db is None:
            return ToolResult(False, error="no_database", tool_name=tool_name)
        is_flight = kind == InquiryTypeEnum.FLIGHT
        if is_flight and (entities.origin or entities.flight_destination):
            # "Tunis → Paris" when both ends are known, otherwise the single city we have
            destination = " → ".join(_clean(p) for p in (entities.origin, entities.flight_destination) if p)
        else:
            destination = ", ".join(_clean(d) for d in entities.destinations) or None
        departure: date | None = None
        return_date: date | None = None
        for d in entities.dates:
            try:
                if d.type == "range":
                    first, second = d.normalized.split("/")
                    departure, return_date = date.fromisoformat(first), date.fromisoformat(second)
                    break
                if d.type == "absolute" and departure is None:
                    departure = date.fromisoformat(d.normalized)
            except ValueError:
                continue
        has_destination = bool(entities.flight_destination) if is_flight and entities.origin else bool(destination)
        missing = [
            label
            for label, present in (
                ("destination", has_destination),
                ("origin", not is_flight or entities.origin or not entities.flight_destination),
                ("dates", departure or entities.dates),
                ("travelers", entities.travelers),
            )
            if not present
        ]
        base = {"inquiry_type": kind.value, "missing_fields": missing}
        hotel_extra: dict[str, Any] = {}
        if resume is not None:  # the customer has just given the contact details: the searches are not run twice
            hotel_extra, flight_data = resume.get("hotel_extra", {}), resume.get("flight_data", {})
        else:
            if kind == InquiryTypeEnum.HOTEL:
                outcome = await self._hotel_search(entities, tool_name)
                if isinstance(outcome, ToolResult):
                    return outcome  # offers to choose from, or one more question: nothing is recorded yet
                hotel_extra = outcome  # {} or a note ("no_results"): the inquiry is recorded for an advisor as before
            if not (destination or entities.dates or entities.travelers):
                return ToolResult(True, {**base, "status": "need_details"}, tool_name=tool_name)
            flight_data = await self._search_flights(entities, departure) if is_flight else {}  # searched first: the best option goes on the inquiry
            if enabled_tools is not None and "create_inquiry" not in enabled_tools:  # this agent may search but not record requests
                return ToolResult(False, error="tool_disabled:create_inquiry", tool_name=tool_name)
            if contact is not None and contact.missing():  # ready to record, but nobody to call back yet
                pending = {"kind": "inquiry", "extras": {"hotel_extra": hotel_extra, "flight_data": flight_data}}
                return _need_contact(contact, tool_name, kind.value, pending)
        if (duplicate := await self._already_pending(db, conversation_id, kind, tool_name, org_id)) is not None:
            return duplicate
        inquiry = await self._inquiries.create(
            db,
            org_id=org_id,
            conversation_id=uuid.UUID(conversation_id),
            inquiry_type=kind,
            destination=destination,
            departure_date=departure,
            return_date=return_date,
            travelers=entities.travelers,
            budget=entities.budget,
            language=language,
            raw_message=message,
            customer_phone=(contact.phone if contact else None) or entities.phone,
            status=InquiryStatusEnum.PENDING_APPROVAL,  # the agent only collects; a human confirms on the dashboard
            agent_summary=_agent_summary(is_flight, destination, departure, return_date, entities.travelers, entities.budget, contact),
            agent_recommendation=_recommendation(flight_data, entities.travelers),
            customer_name=contact.name if contact else None,
            callback_time=contact.callback_time if contact else None,
        )
        await _open_inbox_conversation(db, org_id, inquiry)
        await _start_workflow(db, org_id, inquiry, "flight_inquiry" if is_flight else "hotel_inquiry")
        data = {
            **base, "status": "recorded", "inquiry_status": InquiryStatusEnum.PENDING_APPROVAL.value,
            "inquiry_id": str(inquiry.id), "reference": str(inquiry.id)[:8].upper(), "destination": destination,
            "dates": [d.raw for d in entities.dates], "travelers": entities.travelers,
            "budget": entities.budget, "next_step": "advisor_callback", **flight_data, **hotel_extra,
        }
        return ToolResult(True, data, tool_name=tool_name)

    async def _already_pending(
        self, db: AsyncSession, conversation_id: str, kind: InquiryTypeEnum, tool_name: str, org_id: uuid.UUID = DEMO_ORG_ID,
    ) -> ToolResult | None:
        """Idempotency: one pending_approval inquiry per session and kind. A retry (network hiccup, a repeated voice turn)
        gets the existing inquiry and its reference back instead of creating a second one for the agency to approve.
        Application-level check; the unique index comes with the Phase 1 migration (org_id)."""
        find = getattr(self._inquiries, "find_pending_for_session", None)  # a repository without it (a test double) skips the check
        existing = await find(db, uuid.UUID(conversation_id), kind, org_id=org_id) if find is not None else None
        if existing is None:
            return None
        logger.info("Inquiry %s already pending for this session: not creating another", str(existing.id)[:8])
        data = {
            "inquiry_type": kind.value, "status": "recorded", "inquiry_status": InquiryStatusEnum.PENDING_APPROVAL.value,
            "inquiry_id": str(existing.id), "reference": str(existing.id)[:8].upper(), "destination": existing.destination,
            "travelers": existing.travelers, "next_step": "advisor_callback", "already_recorded": True,
        }
        return ToolResult(True, data, tool_name=tool_name)

    # ------------------------------------------------------------------ hotels (TripAdvisor)
    @staticmethod
    def _stay(entities: EntityResult) -> tuple[date | None, date | None]:
        for d in entities.dates:
            if d.type == "range" and "/" in d.normalized:
                try:
                    first, _, second = d.normalized.partition("/")
                    return date.fromisoformat(first), date.fromisoformat(second)
                except ValueError:
                    return None, None
        return None, None

    @staticmethod
    def _search_name(key: str) -> str:
        """Name to look a city up with: catalogue slugs are English city names ("new-york" -> "new york")."""
        slug = resolve_destination(key)
        if slug is None and key.startswith("raw:"):
            return key.removeprefix("raw:")  # a place we do not carry: searched exactly as the customer wrote it
        return (slug or key).replace("-", " ")

    async def _hotel_search(self, entities: EntityResult, tool_name: str) -> ToolResult | dict[str, Any]:
        """Real hotel offers (TripAdvisor). Returns a ToolResult (offers to choose from, or one more question) or a dict
        (possibly empty) meaning "no search happened or it found nothing: record the inquiry for an advisor"."""
        service = self._hotel_provider()
        if service is None:
            return {}
        city = first_city(entities.destinations)  # "raw:Sorry" is not a city
        label = _clean(city) if city else None
        check_in, check_out = self._stay(entities)
        today = date.today()
        missing = [
            name for name, ok in (
                ("destination", city is not None),
                ("dates", bool(check_in and check_out and check_in >= today and check_out > check_in)),
                ("travelers", bool(entities.travelers)),
            ) if not ok
        ]
        if missing:  # nothing is recorded until there is something to search (and then to choose)
            return ToolResult(True, {"inquiry_type": "hotel", "status": "need_details", "missing_fields": missing, "destination": label,
                                     "hotel_search": "needs_details"}, tool_name=tool_name)
        assert city and check_in and check_out and entities.travelers
        try:
            found = await service.search_hotels(self._search_name(city), check_in.isoformat(), check_out.isoformat(),
                                                adults=entities.travelers, max_results=5)
        except Exception as exc:  # noqa: BLE001 - any source error: the advisor still follows up
            logger.warning("Hotel search in %s failed: %s", label, type(exc).__name__)
            if str(exc) == "unknown city":  # TripAdvisor does not know the place: same as no result, the advisor follows up
                return {"hotel_search": "no_results", "check_in": check_in.isoformat(), "check_out": check_out.isoformat()}
            return {}
        if not found.offers:
            return {"hotel_search": "no_results", "check_in": check_in.isoformat(), "check_out": check_out.isoformat()}
        offers = found.offers
        budget = _budget_in_dinars(entities)
        within = [o for o in offers if budget is not None and o.currency == "TND" and o.total_price <= budget]
        if budget is not None and within:
            offers = within + [o for o in offers if o not in within]  # what fits the budget first; the rest stays visible
        state = [{**o.to_state(i), "city": label} for i, o in enumerate(offers, 1)]  # the display name, for the inquiry later
        data: dict[str, Any] = {
            "inquiry_type": "hotel", "status": "options", "hotel_search": "results", "destination": label,
            "check_in": found.check_in, "check_out": found.check_out, "nights": found.nights, "guests": found.guests,
            "price_basis": getattr(service, "price_basis", "total for the whole stay and party; price_night = total / nights"),
            "hotel_options": [o.to_llm_dict(i) for i, o in enumerate(offers, 1)],
        }
        if budget is not None:
            data["budget"] = entities.budget
            data["within_budget"] = len(within)
        return ToolResult(True, data, tool_name=tool_name, state={"hotel_offers": state})

    async def confirm_hotel_choice(
        self, chosen: dict[str, Any], entities: EntityResult, conversation_id: str, db: AsyncSession | None, message: str, language: str,
        contact: ContactInfo | None = None, org_id: uuid.UUID = DEMO_ORG_ID, enabled_tools: frozenset[str] | None = None,
    ) -> ToolResult:
        """The customer picked one of the offers shown: re-price it, then record the inquiry with that exact stay.
        Never raises (same contract as `execute`)."""
        tool_name = "submit_hotel_inquiry"
        started = time.perf_counter()
        try:
            result = await self._record_hotel_choice(chosen, entities, conversation_id, db, message, language, tool_name, contact, org_id, enabled_tools)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Recording the chosen hotel failed")
            result = ToolResult(False, error=f"{type(exc).__name__}: {exc}", tool_name=tool_name)
        result.execution_time_ms = (time.perf_counter() - started) * 1000
        return result

    async def _record_hotel_choice(
        self, chosen: dict[str, Any], entities: EntityResult, conversation_id: str, db: AsyncSession | None,
        message: str, language: str, tool_name: str, contact: ContactInfo | None = None, org_id: uuid.UUID = DEMO_ORG_ID,
        enabled_tools: frozenset[str] | None = None,
    ) -> ToolResult:
        if db is None:
            return ToolResult(False, error="no_database", tool_name=tool_name)
        if enabled_tools is not None and "create_inquiry" not in enabled_tools:
            return ToolResult(False, error="tool_disabled:create_inquiry", tool_name=tool_name)
        if contact is not None and contact.missing():  # asked before the price is re-checked: it is checked when recorded
            return _need_contact(contact, tool_name, "hotel", {"kind": "hotel_choice", "chosen": chosen})
        offer, verified, price_changed = dict(chosen), False, None
        service = self._hotel_provider()
        describe = getattr(service, "describe_offer", None)  # the hotel's own details (amenities, breakfast, contacts)
        if describe is not None:
            try:
                offer = await describe(offer)
            except Exception as exc:  # noqa: BLE001 - the choice is recorded with what the list already showed
                logger.warning("Could not complete the chosen hotel: %s", type(exc).__name__)
        reprice = getattr(service, "get_hotel_offer", None)  # a source that cannot re-price leaves the price indicative (unverified)
        if reprice is not None:
            try:
                fresh = await reprice(chosen["offer_id"])
            except Exception as exc:  # noqa: BLE001 - cannot re-check: record the choice, flagged as unverified
                logger.warning("Could not re-price hotel offer: %s", type(exc).__name__)
            else:
                if fresh is None or (fresh.check_in, fresh.check_out) != (chosen["check_in"], chosen["check_out"]):
                    # rooms sell out and prices move: never record a stale offer as if it were bookable (and an offer that
                    # now carries other dates is not the stay the customer was shown)
                    return ToolResult(False, error="offer_expired", tool_name=tool_name)
                verified = True
                if round(fresh.total_price) != round(chosen["total_price"]) or fresh.currency != chosen["currency"]:
                    price_changed = {"from": round(chosen["total_price"]), "to": round(fresh.total_price), "currency": fresh.currency}
                offer = {**fresh.to_state(chosen.get("number", 0)), "number": chosen.get("number")}
        city = chosen.get("city") or (_clean(entities.destinations[0]) if entities.destinations else chosen.get("city_code", ""))
        check_in, check_out = date.fromisoformat(offer["check_in"]), date.fromisoformat(offer["check_out"])
        if (duplicate := await self._already_pending(db, conversation_id, InquiryTypeEnum.HOTEL, tool_name, org_id)) is not None:
            return duplicate
        inquiry = await self._inquiries.create(
            db,
            org_id=org_id,
            conversation_id=uuid.UUID(conversation_id),
            inquiry_type=InquiryTypeEnum.HOTEL,
            destination=f"{offer['hotel_name']}, {city}"[:128],
            departure_date=check_in,
            return_date=check_out,
            travelers=offer["guests"],
            budget=entities.budget,
            language=language,
            raw_message=message,
            customer_phone=(contact.phone if contact else None) or entities.phone,
            customer_name=contact.name if contact else None,
            callback_time=contact.callback_time if contact else None,
            status=InquiryStatusEnum.PENDING_APPROVAL,  # the customer chose; a human still confirms with the hotel
            agent_summary=offer_summary(offer, city) + ("" if verified else "\nAttention : prix non revérifié (indicatif, à confirmer avant toute réservation).")
            + (f"\n{contact.summary_line()}" if contact else ""),
            agent_recommendation=offer_recommendation(offer),
        )
        await _open_inbox_conversation(db, org_id, inquiry)
        await _start_workflow(db, org_id, inquiry, "hotel_inquiry")
        data: dict[str, Any] = {
            "inquiry_type": "hotel", "status": "recorded", "inquiry_status": InquiryStatusEnum.PENDING_APPROVAL.value,
            "inquiry_id": str(inquiry.id), "reference": str(inquiry.id)[:8].upper(), "next_step": "advisor_callback",
            "destination": f"{offer['hotel_name']}, {city}", "travelers": offer["guests"], "verified": verified,
            "chosen_hotel": {
                "hotel": offer["hotel_name"], "check_in": offer["check_in"], "check_out": offer["check_out"], "nights": offer["nights"],
                "guests": offer["guests"], "total": round(offer["total_price"]), "price_night": round(offer["price_per_night"]),
                "currency": offer["currency"], "room": offer.get("room_type"), "breakfast": offer.get("breakfast_included"),
                **{k: v for k, v in (("amenities", (offer.get("amenities") or [])[:6]), ("rating", offer.get("rating")), ("provider", offer.get("provider"))) if v},
            },
        }
        if price_changed:
            data["price_changed"] = price_changed
        return ToolResult(True, data, tool_name=tool_name)

    async def _search_flights(self, entities: EntityResult, departure: date | None) -> dict[str, Any]:
        """Real flight options from Amadeus when the route and a future date are known; {} otherwise.
        A search failure never affects the inquiry: the advisor still follows up."""
        service = self._flight_provider()
        if service is None or departure is None or departure < date.today():
            return {}
        origin, target = iata_code(entities.origin or ""), iata_code(entities.flight_destination or "")
        if not origin or not target or origin == target:
            return {}
        adults = entities.travelers or 1
        try:
            result = await service.search_flights(origin, target, departure.isoformat(), adults=adults)
        except Exception as exc:  # noqa: BLE001 - AmadeusServiceError or anything unexpected
            logger.warning("Flight search %s-%s failed: %s", origin, target, type(exc).__name__)
            return {}
        if not result.offers:
            return {"flight_search": "no_results", "departure_date": departure.isoformat()}
        return {
            "flight_search": "results",
            "departure_date": departure.isoformat(),
            "flight_options": [offer.to_llm_dict() for offer in result.offers],
            "price_basis": f"total price for all {adults} traveler(s) together",  # Amadeus quotes the whole party, not per person
            "message": f"{len(result.offers)} options found; an advisor will confirm availability and finalise the booking.",
        }

    # ------------------------------------------------------------------ FAQ
    @staticmethod
    def _get_faq_answer(message: str) -> ToolResult:
        name = "get_faq_answer"
        entry = find_faq(message)
        if entry is None:
            return ToolResult(True, {"found": False, "available_topics": list_topics()}, tool_name=name)
        return ToolResult(True, {"found": True, "topic": entry.topic, "answer": entry.answer}, tool_name=name)
