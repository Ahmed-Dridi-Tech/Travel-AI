"""Name, phone and callback time are collected, one question at a time, before a flight or hotel request is recorded."""

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.contact import QUESTIONS, ContactInfo, absorb, extract_callback_time, extract_name, looks_like_time, question_for
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry
from app.api.routes.inquiries import to_out
from app.database.models import Inquiry
from app.integrations.llm.mock import MockLLMProvider
from app.nlp.entity_extractor import EntityResult
from tests.unit.test_hotel_flow import CONV, DB, FakeHotels, FakeInquiries, needs_models, registry, stay, stored


# ------------------------------------------------------------------ reading a name
@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Je m'appelle Ahmed Dridi", "Ahmed Dridi"),
        ("mon nom est Sarra Ben Salah", "Sarra Ben Salah"),
        ("My name is John Smith", "John Smith"),
        ("my full name is john smith, call me tomorrow", "John Smith"),
        ("اسمي محمد بن علي", "محمد بن علي"),
        ("esmi Ahmed Dridi", "Ahmed Dridi"),
        ("Ismi Mohamed Ali", "Mohamed Ali"),
    ],
)
def test_an_explicit_name_is_read_at_any_time(text: str, name: str) -> None:
    assert extract_name(text, awaiting=False) == name


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Ahmed Dridi", "Ahmed Dridi"), ("Je suis Ahmed Dridi", "Ahmed Dridi"), ("I'm John Smith", "John Smith"), ("Bonjour Ahmed Dridi", "Ahmed Dridi"),
        ("Ahmed Dridi merci", "Ahmed Dridi"), ("محمد بن علي", "محمد بن علي"), ("أنا محمد بن علي", "محمد بن علي"), ("ena Ahmed Dridi", "Ahmed Dridi"),
        ("mohamed ali", "Mohamed Ali"),
    ],
)
def test_a_bare_name_is_read_only_when_it_was_asked_for(text: str, name: str) -> None:
    assert extract_name(text, awaiting=True) == name
    assert extract_name(text, awaiting=False) is None  # the same words, when nothing was asked, are not a name


@pytest.mark.parametrize("text", ["oui", "merci", "ok", "demain matin", "55 123 456", "Quel est votre nom ?", "météo à Djerba 2 personnes", "", "نعم", "yes please"])
def test_answers_that_are_not_names_are_not_taken_for_one(text: str) -> None:
    assert extract_name(text, awaiting=True) is None


# ------------------------------------------------------------------ reading a callback time (free text, kept as written)
@pytest.mark.parametrize(
    "text",
    ["demain matin", "tomorrow morning", "بكرة الصبح", "ghudwa sbah", "entre 10h et 12h", "l'après-midi", "in the evening", "between 10 and 12", "après 18h",
     "le soir", "العشية", "3chiya", "n'importe quand", "any time", "samedi matin", "3pm", "10:30"],
)
def test_a_callback_time_is_kept_as_the_customer_wrote_it(text: str) -> None:
    assert looks_like_time(text)
    assert extract_callback_time(text, awaiting=True) == text


def test_a_time_is_only_taken_when_asked_for_or_when_the_customer_asks_to_be_called() -> None:
    assert extract_callback_time("demain matin", awaiting=False) is None  # "demain matin" alone could be a weather question
    assert extract_callback_time("rappelez-moi demain matin", awaiting=False) == "rappelez-moi demain matin"
    assert extract_callback_time("call me tomorrow morning", awaiting=False) == "call me tomorrow morning"


def test_an_answer_without_a_time_word_is_kept_when_short_and_when_asked() -> None:
    assert extract_callback_time("quand vous voulez", awaiting=True) == "quand vous voulez"
    assert extract_callback_time("quand vous voulez", awaiting=False) is None
    assert extract_callback_time("comme vous voulez", awaiting=True) == "comme vous voulez"
    assert extract_callback_time("comme vous voulez", awaiting=True, allow_bare=False) is None  # no time word, and the message is about something else
    assert extract_callback_time("Quelle heure est-il ?", awaiting=True) is None  # a question is not an answer
    assert extract_callback_time("un très long message sans aucun rapport avec une heure de rappel précise ou autre", awaiting=True) is None


def nlp(text: str, phone: str | None = None, intent: str = "smalltalk", confidence: float = 0.3, destinations: list[str] | None = None) -> Any:
    return SimpleNamespace(original_text=text, intent=intent, intent_confidence=confidence, is_out_of_domain=False,
                           entities=EntityResult(phone=phone, destinations=destinations or []))


def test_absorb_fills_only_what_was_asked_and_says_whether_the_message_was_an_answer() -> None:
    contact, gave = absorb(ContactInfo(), nlp("Ahmed Dridi"), "name")
    assert contact.name == "Ahmed Dridi" and gave
    contact, gave = absorb(contact, nlp("55 123 456", phone="+21655123456"), "phone")
    assert contact.phone == "+21655123456" and gave
    contact, gave = absorb(contact, nlp("demain matin"), "callback_time")
    assert contact == ContactInfo("Ahmed Dridi", "+21655123456", "demain matin") and gave and not contact.missing()


def test_a_message_about_something_else_is_not_an_answer() -> None:
    contact, gave = absorb(ContactInfo(), nlp("Quel temps à Djerba ?", intent="weather", confidence=0.9, destinations=["djerba"]), "name")
    assert contact == ContactInfo() and not gave
    contact, gave = absorb(ContactInfo("A B"), nlp("Météo à Djerba demain", intent="weather", confidence=0.9, destinations=["djerba"]), "callback_time")
    assert contact.callback_time is None and not gave  # a place in the message: it is a weather question, not a time


def test_the_questions_exist_in_french_english_and_arabic_and_ask_one_thing_each() -> None:
    for group, questions in QUESTIONS.items():
        assert set(questions) == {"name", "phone", "callback_time"}, group
        for text in questions.values():
            assert text.count("?") + text.count("؟") == 1, text
    assert question_for("name", "tun") == QUESTIONS["fr"]["name"]  # an unknown group falls back to French


def test_the_advisor_line_always_has_the_three_fields() -> None:
    assert ContactInfo("Ahmed Dridi", "+21655123456", "demain matin").summary_line() == "Contact : Ahmed Dridi · +21655123456 · à rappeler : demain matin"
    assert "nom non précisé" in ContactInfo().summary_line() and "téléphone non précisé" in ContactInfo().summary_line()


# ------------------------------------------------------------------ the tool: complete requests wait for the contact details
FULL = ContactInfo("Ahmed Dridi", "+21655123456", "demain matin")


async def test_a_complete_hotel_request_without_contact_details_is_not_recorded() -> None:
    inq, service = FakeInquiries(), FakeHotels(offers=[])
    result = await registry(service, inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel", contact=ContactInfo())
    assert result.data["status"] == "need_contact" and result.data["missing_field"] == "name" and inq.created == []
    assert result.state["pending_contact"]["kind"] == "inquiry"


@pytest.mark.parametrize(
    ("contact", "asks"),
    [(ContactInfo(), "name"), (ContactInfo(name="A B"), "phone"), (ContactInfo("A B", "+21655123456"), "callback_time"),
     (ContactInfo(phone="+21655123456"), "name"), (ContactInfo(callback_time="soir"), "name")],
)
async def test_only_what_is_missing_is_asked_and_in_the_agreed_order(contact: ContactInfo, asks: str) -> None:
    result = await registry(FakeHotels(offers=[]), FakeInquiries()).execute("hotel_inquiry", stay(), CONV, DB, message="h", contact=contact)
    assert result.data["missing_field"] == asks


async def test_with_every_detail_the_inquiry_is_recorded_with_them() -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(offers=[]), inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel", contact=FULL)
    assert result.data["status"] == "recorded" and len(inq.created) == 1
    created = inq.created[0]
    assert (created["customer_name"], created["customer_phone"], created["callback_time"]) == ("Ahmed Dridi", "+21655123456", "demain matin")
    assert "Contact : Ahmed Dridi · +21655123456 · à rappeler : demain matin" in created["agent_summary"]


async def test_a_flight_request_waits_for_them_too() -> None:
    inq = FakeInquiries()
    flight = EntityResult(origin="tunis", flight_destination="raw:Paris", destinations=["tunis", "raw:Paris"], travelers=2)
    waiting = await registry(None, inq).execute("flight_inquiry", flight, CONV, DB, message="vol", contact=ContactInfo())
    assert waiting.data["status"] == "need_contact" and inq.created == []
    done = await registry(None, inq).execute("flight_inquiry", flight, CONV, DB, message="vol", contact=FULL, resume=waiting.state["pending_contact"]["extras"])
    assert done.data["status"] == "recorded" and inq.created[0]["customer_name"] == "Ahmed Dridi"


async def test_without_the_contact_argument_nothing_changes() -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(offers=[]), inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel")
    assert result.data["status"] == "recorded" and inq.created[0]["customer_name"] is None


# ------------------------------------------------------------------ whole conversations (real NLP, database, mock LLM)
def asking(service: Any = None) -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: service)
    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=tools, llm=MockLLMProvider(), require_contact=True)


def ask_count(reply: str) -> int:
    return reply.count("?") + reply.count("؟")


@needs_models
async def test_french_flight_request_asks_name_then_phone_then_time_one_at_a_time(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-fr-1"
    first = await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", sid, db_session)
    assert first.response_text == QUESTIONS["fr"]["name"] and first.inquiry_status is None and await stored(db_session, sid) == []

    second = await orch.process("Ahmed Dridi", sid, db_session)
    assert second.response_text == QUESTIONS["fr"]["phone"] and await stored(db_session, sid) == []

    third = await orch.process("55 123 456", sid, db_session)
    assert third.response_text == QUESTIONS["fr"]["callback_time"] and await stored(db_session, sid) == []

    done = await orch.process("demain matin", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    assert done.inquiry_status == "pending_approval" and str(inquiry.id)[:8].upper() in done.response_text
    assert (inquiry.customer_name, inquiry.customer_phone, inquiry.callback_time) == ("Ahmed Dridi", "+21655123456", "demain matin")
    assert "Contact : Ahmed Dridi · +21655123456 · à rappeler : demain matin" in inquiry.agent_summary
    assert inquiry.destination == "Tunis → Paris" and inquiry.travelers == 2  # the request itself was kept while asking
    assert all(ask_count(r) == 1 for r in (first.response_text, second.response_text, third.response_text))


@needs_models
async def test_arabic_hotel_choice_is_asked_for_in_arabic_then_recorded(db_session: AsyncSession) -> None:
    service, orch, sid = FakeHotels(), asking(None), "contact-ar-1"
    orch = asking(service)
    shown = await orch.process("أريد فندق في باريس من 1 الى 10 ديسمبر 2030 لشخصين", sid, db_session)
    assert service.searches and "Hotel Le Marais" in shown.response_text and await stored(db_session, sid) == []

    name_q = await orch.process("2", sid, db_session)  # the customer picks the second hotel
    assert name_q.response_text == QUESTIONS["ar"]["name"] and await stored(db_session, sid) == []

    phone_q = await orch.process("محمد بن علي", sid, db_session)
    assert phone_q.response_text == QUESTIONS["ar"]["phone"] and await stored(db_session, sid) == []

    time_q = await orch.process("رقمي 55123456", sid, db_session)
    assert time_q.response_text == QUESTIONS["ar"]["callback_time"] and await stored(db_session, sid) == []

    done = await orch.process("بكرة الصبح", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    assert done.inquiry_status == "pending_approval" and str(inquiry.id)[:8].upper() in done.response_text
    assert (inquiry.customer_name, inquiry.customer_phone, inquiry.callback_time) == ("محمد بن علي", "+21655123456", "بكرة الصبح")
    assert inquiry.destination == "Grand Hotel Opera, Paris"  # the hotel the customer chose, not another
    assert "Contact : محمد بن علي" in inquiry.agent_summary


@needs_models
async def test_a_phone_given_earlier_is_not_asked_again(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-fr-2"
    await orch.process("mon numéro est 55123456", sid, db_session)
    first = await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", sid, db_session)
    assert first.response_text == QUESTIONS["fr"]["name"]
    second = await orch.process("Sarra Ben Salah", sid, db_session)
    assert second.response_text == QUESTIONS["fr"]["callback_time"]  # the phone question is skipped
    done = await orch.process("le soir", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    assert done.inquiry_status == "pending_approval" and inquiry.customer_phone == "+21655123456" and inquiry.customer_name == "Sarra Ben Salah"


@needs_models
async def test_details_volunteered_in_the_request_are_not_asked_for(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-fr-3"
    first = await orch.process("Je m'appelle Ahmed Dridi, je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", sid, db_session)
    assert first.response_text == QUESTIONS["fr"]["phone"]


@needs_models
async def test_two_answers_in_one_message_are_both_kept(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-fr-4"
    await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", sid, db_session)
    after_name = await orch.process("Ahmed Dridi, mon numéro est 55 123 456", sid, db_session)
    assert after_name.response_text == QUESTIONS["fr"]["callback_time"]


@needs_models
async def test_another_question_in_between_is_answered_and_the_request_waits(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-fr-5"
    await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", sid, db_session)
    weather = await orch.process("quel temps fait-il à Djerba ?", sid, db_session)
    assert weather.tool_used == "get_weather" and await stored(db_session, sid) == []
    again = await orch.process("Ahmed Dridi", sid, db_session)
    assert again.response_text == QUESTIONS["fr"]["phone"]  # still waiting for the contact details of the flight


@needs_models
async def test_english_customer_is_asked_in_english(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-en-1"
    first = await orch.process("I want a flight from Tunis to Paris on 20 December 2030 for 2 people", sid, db_session)
    assert first.response_text == QUESTIONS["en"]["name"]
    await orch.process("John Smith", sid, db_session)
    await orch.process("+216 55 123 456", sid, db_session)
    done = await orch.process("tomorrow morning", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    assert done.inquiry_status == "pending_approval" and inquiry.callback_time == "tomorrow morning"


@needs_models
async def test_tunisian_latin_time_is_accepted(db_session: AsyncSession) -> None:
    orch, sid = asking(), "contact-tn-1"
    await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", sid, db_session)
    await orch.process("Ahmed Dridi", sid, db_session)
    await orch.process("55123456", sid, db_session)
    await orch.process("ghudwa sbah", sid, db_session)
    (inquiry,) = await stored(db_session, sid)
    assert inquiry.callback_time == "ghudwa sbah"


# ------------------------------------------------------------------ what the agency sees
async def test_the_inquiry_api_output_carries_the_three_fields(db_session: AsyncSession) -> None:
    from datetime import datetime, timezone

    from app.database.models import Conversation, InquiryStatusEnum, InquiryTypeEnum
    from app.database.repositories import inquiry_repo

    conversation = Conversation(session_id="contact-api-1", language="fr")
    db_session.add(conversation)
    await db_session.flush()
    inquiry: Inquiry = await inquiry_repo.create(
        db_session, conversation_id=conversation.id, inquiry_type=InquiryTypeEnum.HOTEL, destination="Sousse", language="fr", raw_message="x",
        status=InquiryStatusEnum.PENDING_APPROVAL, customer_name="Ahmed Dridi", customer_phone="+21655123456", callback_time="entre 10h et 12h",
    )
    out = to_out(inquiry)
    assert (out.customer_name, out.customer_phone, out.callback_time) == ("Ahmed Dridi", "+21655123456", "entre 10h et 12h")
    assert datetime.now(timezone.utc) and out.created_at
