"""Hotels in a city the catalogue does not know are searched as typed; every recorded inquiry gives its reference to the customer."""

from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.hotels import HotelRequest, correct_year, place_from_hotel_request
from app.integrations.tripadvisor import TripAdvisorError
from app.nlp.entity_extractor import EntityExtractor
from tests.unit.test_hotel_flow import CONV, DB, FakeHotels, FakeInquiries, needs_models, orchestrator, registry, stay, stored


# ------------------------------------------------------------------ reading a city that no catalogue knows
@pytest.mark.parametrize(
    ("text", "city"),
    [
        ("Est-ce que vous pouvez trouver des hôtels à Jean-Dobain ?", "raw:Jean-Dobain"),
        ("hotel in Wadi Rum from 1 to 10 december 2026 for 2 people", "raw:Wadi Rum"),
        ("je cherche un hôtel à Aix-en-Provence du 1 au 10 décembre", "raw:Aix-En-Provence"),
        ("hôtel à la Marsa pour 2 personnes", "raw:Marsa"),
        ("any hotel near Zarzis?", "raw:Zarzis"),
        ("hôtel à lyon", "raw:Lyon"),
        ("وحبنس على فندق في طوناس", "raw:طوناس"),
    ],
)
def test_the_city_is_read_as_typed(text: str, city: str) -> None:
    assert place_from_hotel_request(text) == city


@pytest.mark.parametrize(
    "text",
    ["je cherche un hôtel", "hôtel à proximité de la plage", "hotel for 2 people", "hôtel du 1 au 10 décembre", "hotel in december", "un hôtel pas cher", "hôtel à 50 dinars", ""],
)
def test_no_city_is_made_up_from_other_words(text: str) -> None:
    assert place_from_hotel_request(text) is None


# ------------------------------------------------------------------ "premier décembre", and "the year is 2026, not 2016"
@pytest.mark.parametrize("text", ["du premier au 10 décembre 2030", "j'arrive le premier décembre 2030"])
def test_premier_is_the_first_day_of_the_month(text: str) -> None:
    dates = EntityExtractor().extract(text).dates
    assert any(d.normalized.startswith("2030-12-01") for d in dates) or any(d.normalized == "2030-12-01" for d in dates), dates


def test_a_year_moves_the_stay_without_touching_the_rest() -> None:
    request = HotelRequest(city="raw:Hammamet", check_in=date(2016, 12, 1), check_out=date(2016, 12, 10), guests=2)
    fixed = correct_year(request, "L'année, c'est 2026, non 2026.")
    assert (fixed.check_in, fixed.check_out, fixed.city, fixed.guests) == (date(2026, 12, 1), date(2026, 12, 10), "raw:Hammamet", 2)
    assert correct_year(HotelRequest(city="x"), "2026") == HotelRequest(city="x")  # nothing to correct without dates
    assert correct_year(request, "pas d'année") == request


# ------------------------------------------------------------------ the search runs for any city, the fallback only when it finds nothing
async def test_an_unknown_city_is_searched_exactly_as_typed() -> None:
    service = FakeHotels()
    result = await registry(service).execute("hotel_inquiry", stay(destinations=["raw:Jean-Dobain"]), CONV, DB, message="hôtel")
    assert service.searches[0][0] == "Jean-Dobain"  # not slugged, not dropped
    assert result.data["status"] == "options" and result.data["destination"] == "Jean Dobain"


async def test_a_catalogue_city_keeps_its_search_name() -> None:
    service = FakeHotels()
    await registry(service).execute("hotel_inquiry", stay(destinations=["raw:Paris"]), CONV, DB, message="hôtel")
    assert service.searches[0][0] == "paris"


async def test_a_city_tripadvisor_cannot_find_falls_back_to_the_inquiry_with_a_reference() -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(error=TripAdvisorError("unknown city")), inq).execute(
        "hotel_inquiry", stay(destinations=["raw:Nowhereville"]), CONV, DB, message="hôtel")
    assert result.data["status"] == "recorded" and result.data["hotel_search"] == "no_results" and len(inq.created) == 1
    assert len(result.data["reference"]) == 8


@pytest.mark.parametrize("error", [TripAdvisorError("down"), TripAdvisorError("refused (HTTP 429)")])
async def test_a_failing_search_also_falls_back_to_the_inquiry_with_a_reference(error: Exception) -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(error=error), inq).execute("hotel_inquiry", stay(destinations=["raw:Jean-Dobain"]), CONV, DB, message="hôtel")
    assert result.data["status"] == "recorded" and result.data["reference"] and len(inq.created) == 1


# ------------------------------------------------------------------ the whole conversation that went wrong (real NLP, database, mock LLM)
@needs_models
async def test_the_failing_conversation_now_searches_and_gives_the_reference(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-unknown-1"
    orch = orchestrator(service)
    first = await orch.process("Est-ce que vous pouvez trouver des hôtels à Jean-Dobain ?", sid, db_session)
    assert service.searches == [] and await stored(db_session, sid) == [], first.response_text  # asking for dates, nothing recorded yet
    await orch.process("J'arrive au premier décembre 2030 et le départ c'est le 10 décembre 2030.", sid, db_session)
    assert service.searches == [] and await stored(db_session, sid) == []  # still no guests
    third = await orch.process("2 personnes, 2 personnes.", sid, db_session)
    assert service.searches == [("Jean-Dobain", "2030-12-01", "2030-12-10", 2)], (service.searches, third.response_text)
    assert "Hotel Le Marais" in third.response_text  # offers shown instead of another confirmation request
    booked = await orch.process("la deuxième", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    reference = str(inquiry.id)[:8].upper()
    assert booked.inquiry_status == "pending_approval" and reference in booked.response_text


@needs_models
async def test_a_wrong_year_is_corrected_and_the_search_then_runs(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-unknown-2"
    orch = orchestrator(service)
    await orch.process("hôtel à Hammamet du 1 au 10 décembre 2016 pour 2 personnes", sid, db_session)
    assert service.searches == []  # a past date is never searched
    await orch.process("Je veux changer l'année, c'est 2030.", sid, db_session)
    assert service.searches == [("hammamet", "2030-12-01", "2030-12-10", 2)], service.searches


@needs_models
async def test_the_reference_is_always_in_the_reply_and_asked_again_later(db_session: AsyncSession) -> None:
    sid = "hotel-unknown-3"
    orch = orchestrator(FakeHotels(error=TripAdvisorError("unknown city")))
    done = await orch.process("hôtel à Jean-Dobain du 1 au 10 décembre 2030 pour 2 personnes", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    reference = str(inquiry.id)[:8].upper()
    assert done.inquiry_status == "pending_approval" and reference in done.response_text  # appended even if the LLM forgets it
    later = await orch.process("Quel est mon ticket ?", sid, db_session)
    assert reference in orch.contexts.get(sid).last_reference  # remembered for the follow-up
    assert later.tool_used != "submit_hotel_inquiry" or reference in later.response_text


@needs_models
async def test_dates_and_guests_read_as_a_destination_question_still_answer_the_open_hotel_request(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-unknown-4"
    orch = orchestrator(service)
    await orch.process("I need a hotel in Hammamet", sid, db_session)
    answer = await orch.process("from 1 to 10 december 2030, 2 people", sid, db_session)
    assert service.searches == [("hammamet", "2030-12-01", "2030-12-10", 2)] and answer.tool_used == "submit_hotel_inquiry", answer.response_text
    weather = await orch.process("what about the weather in Hammamet in december?", sid, db_session)  # a bare month is not a stay detail
    assert weather.tool_used != "submit_hotel_inquiry" or len(service.searches) == 1


# ------------------------------------------------------------------ the open request keeps its city; conversational words are never a city
from app.agent.context import ConversationContext  # noqa: E402
from app.nlp.entity_extractor import EntityResult, is_conversational_word  # noqa: E402

BLOCKED = ["Sorry", "yes", "ok", "oui", "non", "merci", "bonjour", "bye", "heh", "no", "please", "voilà", "parfait", "exactement",
           "confirmed", "Oui merci", "yes please", "raw:Sorry", "شكرا", "behi", "thank you"]


@pytest.mark.parametrize("word", BLOCKED)
def test_conversational_words_are_never_a_city(word: str) -> None:
    assert is_conversational_word(word)


@pytest.mark.parametrize("city", ["Djerba", "raw:Nice", "raw:Paris", "Sousse", "raw:Wadi Rum", "raw:Jean-Dobain", "Tozeur", "raw:Rome"])
def test_real_places_are_not_blocked(city: str) -> None:
    assert not is_conversational_word(city)


@pytest.mark.parametrize("text", [f"hotel in {w}" for w in ("Sorry", "Merci", "Parfait", "Oui", "Bye")])
def test_a_blocked_word_after_hotel_in_is_no_city(text: str) -> None:
    assert place_from_hotel_request(text) is None


def test_a_blocked_word_never_replaces_the_city_already_collected() -> None:
    request = HotelRequest(city="djerba").merged_with(HotelRequest(city="raw:Sorry"))
    assert request.city == "djerba"
    assert HotelRequest().merged_with(HotelRequest(city="raw:Sorry")).city is None  # and alone it is "no city provided"


def test_the_only_candidate_being_blocked_means_no_city() -> None:
    from app.agent.hotels import request_from_entities
    assert request_from_entities(EntityResult(destinations=["raw:Sorry"])).city is None
    assert request_from_entities(EntityResult(destinations=["raw:Sorry", "djerba"])).city == "djerba"


def test_blocked_words_are_not_remembered_as_the_last_destination() -> None:
    from types import SimpleNamespace
    ctx = ConversationContext("s")
    ctx.update_from_nlp(SimpleNamespace(language="fr", language_confidence=0.0, is_out_of_domain=False, intent="hotel_inquiry",
                                        phone=None, destinations=["raw:Sorry", "djerba"]))  # type: ignore[arg-type]
    assert ctx.last_destinations == ["djerba"]


async def test_no_city_means_ask_for_it_not_record_a_fallback_inquiry() -> None:
    inq, service = FakeInquiries(), FakeHotels()
    result = await registry(service, inq).execute("hotel_inquiry", stay(destinations=["raw:Sorry"]), CONV, DB, message="hôtel")
    assert result.data["status"] == "need_details" and "destination" in result.data["missing_fields"]
    assert service.searches == [] and inq.created == []


@needs_models
async def test_djerba_then_dates_and_guests_searches_djerba(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-ctx-1"
    orch = orchestrator(service)
    await orch.process("hôtel à Djerba", sid, db_session)
    assert orch.contexts.get(sid).hotel_request.city == "djerba"
    answer = await orch.process("from 1 to 10 December 2030 for 3 people", sid, db_session)
    assert service.searches == [("djerba", "2030-12-01", "2030-12-10", 3)], (service.searches, answer.response_text)
    assert answer.tool_used == "submit_hotel_inquiry" and "Hotel Le Marais" in answer.response_text  # offers, not a fallback inquiry
    assert await stored(db_session, sid) == []


@needs_models
async def test_djerba_survives_sorry_and_other_small_talk_in_between(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-ctx-2"
    orch = orchestrator(service)
    await orch.process("hôtel à Djerba", sid, db_session)
    for chatter in ("Sorry", "yes", "hotel Sorry please", "merci"):
        await orch.process(chatter, sid, db_session)
    request = orch.contexts.get(sid).hotel_request
    assert request is not None and request.city == "djerba"
    assert "Sorry" not in " ".join(orch.contexts.get(sid).last_destinations)
    await orch.process("from 1 to 10 December 2030 for 3 people", sid, db_session)
    assert service.searches == [("djerba", "2030-12-01", "2030-12-10", 3)], service.searches


@needs_models
async def test_a_city_lost_from_the_request_is_re_read_from_the_last_destination(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-ctx-3"
    orch = orchestrator(service)
    await orch.process("météo à Djerba", sid, db_session)  # a destination named in an earlier message
    await orch.process("je cherche un hôtel", sid, db_session)
    orch.contexts.get(sid).hotel_request = HotelRequest()  # the request is still open but lost its city
    await orch.process("from 1 to 10 December 2030 for 3 people", sid, db_session)
    assert service.searches and service.searches[0][0] == "djerba"
