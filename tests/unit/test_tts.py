"""gTTS wrapper with gTTS itself mocked (the real one calls Google over the network)."""

from typing import Any

import pytest

gtts = pytest.importorskip("gtts")

from app.integrations.tts import GTTSService, TTSError  # noqa: E402


class FakeGTTS:
    calls: list[dict[str, Any]] = []

    def __init__(self, text: str, lang: str, slow: bool) -> None:
        FakeGTTS.calls.append({"text": text, "lang": lang, "slow": slow})

    def write_to_fp(self, fp: Any) -> None:
        fp.write(b"ID3-fake-mp3")


class BrokenGTTS(FakeGTTS):
    def write_to_fp(self, fp: Any) -> None:
        raise OSError("no internet")


@pytest.fixture(autouse=True)
def fake_gtts(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeGTTS.calls = []
    monkeypatch.setattr(gtts, "gTTS", FakeGTTS)


def test_synthesize_returns_bytes() -> None:
    audio = GTTSService().synthesize("Bonjour", "fr")
    assert audio == b"ID3-fake-mp3" and isinstance(audio, bytes)
    assert FakeGTTS.calls == [{"text": "Bonjour", "lang": "fr", "slow": False}]


@pytest.mark.parametrize(
    ("language", "expected"),
    [("fr", "fr"), ("en", "en"), ("ar", "ar"), ("tun_ar", "ar"), ("tun_lat", "fr"), ("unknown", "fr"), ("de", "fr")],
)
def test_language_fallback(language: str, expected: str) -> None:
    GTTSService().synthesize("x", language)
    assert FakeGTTS.calls[-1]["lang"] == expected


def test_failure_becomes_tts_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gtts, "gTTS", BrokenGTTS)
    with pytest.raises(TTSError):
        GTTSService().synthesize("x", "fr")


def test_synthesize_to_file(tmp_path: Any) -> None:
    target = tmp_path / "out.mp3"
    GTTSService().synthesize_to_file("Bonjour", "fr", str(target))
    assert target.read_bytes() == b"ID3-fake-mp3"
