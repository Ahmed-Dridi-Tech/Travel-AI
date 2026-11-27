import asyncio
import os
import secrets
import sys
from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# The JWT signing key for the whole test session: random every run, never written down anywhere.
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))

# psycopg's async mode cannot run on Windows' default ProactorEventLoop.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Session inside an outer transaction + SAVEPOINT; everything is rolled back after the test."""
    from app.core.config import get_settings

    engine = create_async_engine(
        get_settings().database_url, poolclass=NullPool, connect_args={"connect_timeout": 5}
    )
    try:
        conn = await engine.connect()
        await conn.execute(text("SELECT 1 FROM messages LIMIT 1"))
        await conn.rollback()
    except Exception as exc:  # noqa: BLE001
        await engine.dispose()
        pytest.skip(f"database/schema unavailable: {exc}")
    trans = await conn.begin()
    session = AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
    try:
        yield session
    finally:
        await session.close()
        await trans.rollback()
        await conn.close()
        await engine.dispose()


@pytest.fixture(autouse=True)
def open_agency_endpoints(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[None]:
    """Tests call the analytics/inquiry endpoints without a key, whatever ANALYTICS_API_KEY holds in the
    developer's .env (an empty environment variable wins over .env). Tests of the key itself set their own."""
    from app.core.config import get_settings
    from app.integrations.amadeus import get_amadeus_service
    from app.integrations.tripadvisor import get_tripadvisor_service
    from app.integrations.whatsapp import get_whatsapp_service

    monkeypatch.setenv("ANALYTICS_API_KEY", "")
    from app.workers import tasks

    monkeypatch.setattr(tasks, "AUTO_START", False)  # a workflow started in the background would look for rows the test never committed
    monkeypatch.setenv("OUTBOX_ENABLED", "false")  # and no test app runs the outbox processor
    monkeypatch.setenv("REQUIRE_CONTACT_DETAILS", "false")  # tests of the contact questions ask for them explicitly
    for name in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"):  # no test may ever send a real WhatsApp message
        monkeypatch.setenv(name, "")
    if request.node.get_closest_marker("live_amadeus") is None:  # nor call the real Amadeus: only tests marked live_amadeus may
        for name in ("AMADEUS_API_KEY", "AMADEUS_API_SECRET"):
            monkeypatch.setenv(name, "")
    if request.node.get_closest_marker("live_tripadvisor") is None:  # same for the hotel API: its monthly quota is real money
        monkeypatch.setenv("RAPIDAPI_KEY", "")
    get_settings.cache_clear()
    get_whatsapp_service.cache_clear()
    get_amadeus_service.cache_clear()
    get_tripadvisor_service.cache_clear()
    yield
    get_settings.cache_clear()
    get_whatsapp_service.cache_clear()
    get_amadeus_service.cache_clear()
    get_tripadvisor_service.cache_clear()
