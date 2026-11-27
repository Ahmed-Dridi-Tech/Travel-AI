"""GET /api/v1/voice/token: the LiveKit room token the browser uses to join the voice call."""

import time
import uuid

import httpx
import jwt
import pytest

from app.api.routes import voice
from app.core import ratelimit
from app.core.config import get_settings
from tests.integration.test_voice_api import client, stt, tts  # noqa: F401  (fixtures imported on purpose)

SECRET = "test-secret-which-is-long-enough-for-hs256-signing"


@pytest.fixture(autouse=True)
def livekit_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"LIVEKIT_URL": "wss://example.livekit.cloud", "LIVEKIT_API_KEY": "APItestkey", "LIVEKIT_API_SECRET": SECRET}.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    voice.token_limiter.reset()


def claims(token: str) -> dict:  # type: ignore[type-arg]
    return jwt.decode(token, SECRET, algorithms=["HS256"], options={"verify_aud": False})


async def test_the_token_joins_only_the_chat_session_room_and_only_for_a_few_minutes(client: httpx.AsyncClient) -> None:
    sid = str(uuid.uuid4())
    r = await client.get("/api/v1/voice/token", params={"session_id": sid})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"token", "url", "room", "identity", "expires_in"}
    assert body["url"] == "wss://example.livekit.cloud" and body["room"] == sid and body["expires_in"] == 600
    assert body["identity"].startswith("web-") and len(body["identity"]) == len("web-") + 12

    data = claims(body["token"])
    assert data["iss"] == "APItestkey" and data["sub"] == body["identity"]
    assert data["video"]["room"] == sid and data["video"]["roomJoin"] is True  # one room: the chat session
    assert data["exp"] - data["nbf"] <= 600 and data["exp"] > time.time()  # short-lived
    assert data["video"]["canPublish"] is True and data["video"]["canSubscribe"] is True
    assert data["video"].get("canPublishData", False) is False  # no data channel
    assert data["video"]["canPublishSources"] == ["microphone"]  # no camera, no screen share
    for dangerous in ("roomAdmin", "roomCreate", "roomList", "roomRecord", "ingressAdmin", "hidden", "recorder"):
        assert not data["video"].get(dangerous), dangerous


async def test_every_call_gets_its_own_identity(client: httpx.AsyncClient) -> None:
    first = (await client.get("/api/v1/voice/token", params={"session_id": "abc"})).json()
    second = (await client.get("/api/v1/voice/token", params={"session_id": "abc"})).json()
    assert first["identity"] != second["identity"] and first["token"] != second["token"]  # two tabs never collide in the room


async def test_the_secret_never_leaves_the_server(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/voice/token", params={"session_id": "abc"})
    assert SECRET not in r.text and "APItestkey" not in r.json()["token"].split(".")[2]  # the key id is in the claims, never the secret


@pytest.mark.parametrize("seconds", [30, 600, 3600])
async def test_the_lifetime_follows_the_setting_with_a_floor(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    monkeypatch.setenv("VOICE_TOKEN_TTL_SECONDS", str(seconds))
    get_settings.cache_clear()
    body = (await client.get("/api/v1/voice/token", params={"session_id": "abc"})).json()
    assert body["expires_in"] == max(seconds, 60)
    data = claims(body["token"])
    assert data["exp"] - data["nbf"] <= max(seconds, 60) + 1


@pytest.mark.parametrize("missing", ["LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"])
async def test_not_configured_is_a_503_so_the_web_app_can_fall_back(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    monkeypatch.setenv(missing, "")
    get_settings.cache_clear()
    r = await client.get("/api/v1/voice/token", params={"session_id": "abc"})
    assert r.status_code == 503 and "not configured" in r.json()["detail"]


async def test_example_placeholders_count_as_not_configured(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LIVEKIT_API_KEY", "your-key")
    get_settings.cache_clear()
    assert (await client.get("/api/v1/voice/token", params={"session_id": "abc"})).status_code == 503


@pytest.mark.parametrize("session_id", ["", "has space", "../etc/passwd", "a/b", "x" * 129, "emoji-😀", "semi;colon"])
async def test_a_session_id_that_is_not_a_plain_identifier_is_refused(client: httpx.AsyncClient, session_id: str) -> None:
    assert (await client.get("/api/v1/voice/token", params={"session_id": session_id})).status_code == 422


async def test_the_session_id_is_required(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/voice/token")).status_code == 422


@pytest.mark.parametrize("session_id", ["abc", "550e8400-e29b-41d4-a716-446655440000", "a_b-C9", "x" * 128])
async def test_real_session_ids_are_accepted(client: httpx.AsyncClient, session_id: str) -> None:
    assert (await client.get("/api/v1/voice/token", params={"session_id": session_id})).status_code == 200


async def test_a_loop_cannot_mint_tokens_without_end(client: httpx.AsyncClient) -> None:
    statuses = [(await client.get("/api/v1/voice/token", params={"session_id": "abc"})).status_code for _ in range(voice.TOKEN_RATE_LIMIT + 3)]
    assert statuses[: voice.TOKEN_RATE_LIMIT] == [200] * voice.TOKEN_RATE_LIMIT and statuses[voice.TOKEN_RATE_LIMIT:] == [429] * 3


async def test_a_refused_request_does_not_use_up_the_budget(client: httpx.AsyncClient) -> None:
    for _ in range(voice.TOKEN_RATE_LIMIT * 2):
        await client.get("/api/v1/voice/token", params={"session_id": "bad id"})  # 422 before the limiter
    assert (await client.get("/api/v1/voice/token", params={"session_id": "abc"})).status_code == 200


def test_the_limiter_is_per_client_and_forgets_after_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock["now"])
    limiter = voice.RateLimiter(2, 60.0)
    assert limiter.allow("a") and limiter.allow("a") and not limiter.allow("a")
    assert limiter.allow("b")  # another client has its own budget
    clock["now"] += 61
    assert limiter.allow("a")  # the window passed
    limiter.reset()
    assert limiter.allow("b") and limiter.allow("b")
