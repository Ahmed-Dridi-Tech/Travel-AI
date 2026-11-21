"""Voice endpoints with fake Whisper/gTTS engines (no model, no network); the temp-file handling is real."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.api.routes import voice
from app.integrations.stt import STTError, TranscriptionResult
from app.main import create_app


class FakeSTT:
    def __init__(self) -> None:
        self.paths: list[Path] = []
        self.error: Exception | None = None

    def transcribe(self, audio_path: str) -> TranscriptionResult:
        path = Path(audio_path)
        assert path.exists()  # the file is on disk while Whisper reads it
        self.paths.append(path)
        if self.error:
            raise self.error
        return TranscriptionResult(text="météo Djerba", language="fr", confidence=None)


class FakeTTS:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def synthesize(self, text: str, language: str) -> bytes:
        self.calls.append((text, language))
        return b"ID3-fake-mp3"


@pytest.fixture
def stt() -> FakeSTT:
    return FakeSTT()


@pytest.fixture
def tts() -> FakeTTS:
    return FakeTTS()


@pytest.fixture(autouse=True)
def temp_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(voice, "TEMP_DIR", tmp_path / "temp")
    return tmp_path / "temp"


@pytest_asyncio.fixture
async def client(stt: FakeSTT, tts: FakeTTS) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()
    app.dependency_overrides[voice.get_stt] = lambda: stt
    app.dependency_overrides[voice.get_tts] = lambda: tts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_tts_endpoint(client: httpx.AsyncClient, tts: FakeTTS) -> None:
    r = await client.post("/api/v1/voice/synthesize", json={"text": "Bonjour, bienvenue chez Rihla", "language": "fr"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
    assert r.content == b"ID3-fake-mp3" and tts.calls == [("Bonjour, bienvenue chez Rihla", "fr")]


@pytest.mark.parametrize("payload", [{"text": "x" * 501, "language": "fr"}, {"text": "   "}, {"language": "fr"}])
async def test_tts_rejects_bad_text(client: httpx.AsyncClient, payload: dict[str, str]) -> None:
    assert (await client.post("/api/v1/voice/synthesize", json=payload)).status_code == 422


async def test_tts_accepts_exactly_500_characters(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/v1/voice/synthesize", json={"text": "x" * 500})).status_code == 200


async def test_tts_failure_is_a_502(client: httpx.AsyncClient, tts: FakeTTS) -> None:
    from app.integrations.tts import TTSError

    def broken(text: str, language: str) -> bytes:
        raise TTSError("no internet")

    tts.synthesize = broken  # type: ignore[method-assign]
    assert (await client.post("/api/v1/voice/synthesize", json={"text": "Bonjour"})).status_code == 502


async def test_transcribe_endpoint_no_file(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/v1/voice/transcribe")).status_code == 422


async def test_transcribe_returns_text_and_deletes_the_temp_file(
    client: httpx.AsyncClient, stt: FakeSTT, temp_dir: Path
) -> None:
    r = await client.post("/api/v1/voice/transcribe", files={"file": ("clip.wav", b"RIFFfake", "audio/wav")})
    assert r.status_code == 200 and r.json() == {"text": "météo Djerba", "whisper_language": "fr"}
    assert stt.paths[0].suffix == ".wav" and not stt.paths[0].exists() and list(temp_dir.iterdir()) == []


async def test_client_filename_never_reaches_the_disk(client: httpx.AsyncClient, stt: FakeSTT) -> None:
    await client.post("/api/v1/voice/transcribe", files={"file": ("../../evil.py", b"data", "audio/wav")})
    assert stt.paths[0].suffix == ".wav" and stt.paths[0].parent == voice.TEMP_DIR and "evil" not in stt.paths[0].name


async def test_transcribe_failure_is_a_422_and_still_cleans_up(
    client: httpx.AsyncClient, stt: FakeSTT, temp_dir: Path
) -> None:
    stt.error = STTError("corrupt")
    r = await client.post("/api/v1/voice/transcribe", files={"file": ("clip.webm", b"junk", "audio/webm")})
    assert r.status_code == 422 and list(temp_dir.iterdir()) == []


async def test_transcribe_rejects_empty_and_oversized_files(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await client.post("/api/v1/voice/transcribe", files={"file": ("a.wav", b"", "audio/wav")})).status_code == 422
    monkeypatch.setattr(voice, "MAX_AUDIO_BYTES", 10)
    assert (await client.post("/api/v1/voice/transcribe", files={"file": ("a.wav", b"x" * 11, "audio/wav")})).status_code == 413


async def test_voice_health(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/v1/voice/health")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"whisper", "tts"} and body["whisper"] in {"ready", "downloading", "unavailable", "ffmpeg_missing"}
    assert body["tts"] in {"ready", "unavailable"}
