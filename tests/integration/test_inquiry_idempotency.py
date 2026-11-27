"""One pending_approval inquiry per chat session and kind: a retried call returns the existing one, never a second row."""

import uuid
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import ToolRegistry
from app.database.models import Conversation, Inquiry, InquiryStatusEnum, InquiryTypeEnum
from app.database.repositories import inquiry_repo
from app.nlp.entity_extractor import DateEntity, EntityResult


def hotel_entities() -> EntityResult:
    return EntityResult(
        destinations=["sousse"], dates=[DateEntity(raw="du 20 au 27 décembre", normalized="2099-12-20/2099-12-27", type="range")], travelers=2,
    )


def flight_entities() -> EntityResult:
    return EntityResult(
        destinations=["paris"], origin="tunis", flight_destination="paris",
        dates=[DateEntity(raw="le 20 décembre", normalized="2099-12-20", type="absolute")], travelers=1,
    )


def registry() -> ToolRegistry:
    # no weather/flight/hotel services: the inquiry is recorded from what the customer said (as with missing API keys)
    return ToolRegistry(flight_provider=lambda: None, hotel_provider=lambda: None)


async def new_conversation(db: AsyncSession, session_id: str | None = None) -> Conversation:
    conv = Conversation(session_id=session_id or f"idem-{uuid.uuid4()}", language="fr")
    db.add(conv)
    await db.flush()
    return conv


async def count(db: AsyncSession, session_id: str, kind: InquiryTypeEnum) -> int:
    stmt = (
        select(func.count()).select_from(Inquiry).join(Conversation, Conversation.id == Inquiry.conversation_id)
        .where(Conversation.session_id == session_id, Inquiry.inquiry_type == kind)
    )
    return int((await db.execute(stmt)).scalar_one())


async def test_submitting_the_same_hotel_inquiry_twice_creates_one_row(db_session: AsyncSession) -> None:
    conv = await new_conversation(db_session)
    tools = registry()
    first = await tools.execute("hotel_inquiry", hotel_entities(), str(conv.id), db_session, message="un hôtel à Sousse")
    second = await tools.execute("hotel_inquiry", hotel_entities(), str(conv.id), db_session, message="un hôtel à Sousse")
    assert first.success and second.success
    assert second.data["inquiry_id"] == first.data["inquiry_id"] and second.data["reference"] == first.data["reference"]
    assert "already_recorded" not in first.data and second.data["already_recorded"] is True
    assert await count(db_session, conv.session_id, InquiryTypeEnum.HOTEL) == 1


async def test_flight_inquiry_is_idempotent_too(db_session: AsyncSession) -> None:
    conv = await new_conversation(db_session)
    tools = registry()
    first = await tools.execute("flight_inquiry", flight_entities(), str(conv.id), db_session, message="vol Tunis Paris")
    second = await tools.execute("flight_inquiry", flight_entities(), str(conv.id), db_session, message="vol Tunis Paris")
    assert second.data["inquiry_id"] == first.data["inquiry_id"]
    assert await count(db_session, conv.session_id, InquiryTypeEnum.FLIGHT) == 1


async def test_a_second_conversation_row_of_the_same_session_is_covered(db_session: AsyncSession) -> None:
    """The session id is what the web app and the voice agent share; the check follows it, not only the conversation id."""
    first_conv = await new_conversation(db_session)
    other_conv = await new_conversation(db_session, first_conv.session_id)
    tools = registry()
    first = await tools.execute("hotel_inquiry", hotel_entities(), str(first_conv.id), db_session, message="x")
    second = await tools.execute("hotel_inquiry", hotel_entities(), str(other_conv.id), db_session, message="x")
    assert second.data["inquiry_id"] == first.data["inquiry_id"]
    assert await count(db_session, first_conv.session_id, InquiryTypeEnum.HOTEL) == 1


async def test_different_kind_or_different_session_is_not_blocked(db_session: AsyncSession) -> None:
    conv, other = await new_conversation(db_session), await new_conversation(db_session)
    tools = registry()
    hotel = await tools.execute("hotel_inquiry", hotel_entities(), str(conv.id), db_session, message="x")
    flight = await tools.execute("flight_inquiry", flight_entities(), str(conv.id), db_session, message="x")
    elsewhere = await tools.execute("hotel_inquiry", hotel_entities(), str(other.id), db_session, message="x")
    assert len({hotel.data["inquiry_id"], flight.data["inquiry_id"], elsewhere.data["inquiry_id"]}) == 3


@pytest.mark.parametrize("decided", [InquiryStatusEnum.APPROVED, InquiryStatusEnum.REJECTED])
async def test_a_decided_inquiry_does_not_block_a_new_request(db_session: AsyncSession, decided: InquiryStatusEnum) -> None:
    conv = await new_conversation(db_session)
    old = await inquiry_repo.create(
        db_session, conversation_id=conv.id, inquiry_type=InquiryTypeEnum.HOTEL, destination="Djerba", language="fr", raw_message="x",
        status=decided, departure_date=date(2099, 1, 1),
    )
    fresh = await registry().execute("hotel_inquiry", hotel_entities(), str(conv.id), db_session, message="un hôtel à Sousse")
    assert fresh.success and fresh.data["inquiry_id"] != str(old.id) and "already_recorded" not in fresh.data
    assert await count(db_session, conv.session_id, InquiryTypeEnum.HOTEL) == 2
