"""Whisper wrapper (no model is loaded: a fake stands in) and the gTTS language table."""

import shutil
from typing import Any

import pytest

pytest.importorskip("whisper")

from app.integrations import stt  # noqa: E402
from app.integrations.stt import STTError, TranscriptionResult, WhisperSTT  # noqa: E402
from app.integrations.tts import GTTSService  # noqa: E402


class FakeModel:
    def __init__(self, result: dict[str, Any] | Exception) -> None:
        self.result = result
        self.kwargs: dict[str, Any] = {}

    def transcribe(self, path: str, **kwargs: Any) -> dict[str, Any]:
        self.kwargs = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def make(model: FakeModel) -> WhisperSTT:
    engine = object.__new__(WhisperSTT)  # skip __init__: it would load the real checkpoint
    engine.model_size, engine.model = "base", model
    return engine


def test_transcription_result_dataclass() -> None:
    result = TranscriptionResult(text="météo Djerba", language="fr", confidence=None)
    assert (result.text, result.language, result.confidence) == ("météo Djerba", "fr", None)


def test_gtts_language_mapping() -> None:
    assert GTTSService.LANGUAGE_TO_GTTS == {
        "fr": "fr", "en": "en", "ar": "ar", "tun_ar": "ar", "tun_lat": "fr", "unknown": "fr",
    }


def test_transcribe_strips_text_and_reports_whisper_language(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "ffmpeg.exe")
    model = FakeModel({"text": "  météo Djerba \n", "language": "fr"})
    result = make(model).transcribe("clip.wav")
    assert (result.text, result.language, result.confidence) == ("météo Djerba", "fr", None)
    assert model.kwargs["task"] == "transcribe"


def test_language_is_restricted_to_supported_languages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "ffmpeg.exe")
    model = FakeModel({"text": "météo Djerba", "language": "fr"})
    engine = make(model)
    monkeypatch.setattr(WhisperSTT, "_detect_language", lambda self, path: "fr")
    engine.transcribe("clip.wav")
    assert model.kwargs["language"] == "fr" and model.kwargs["initial_prompt"] == stt.FRENCH_PROMPT
    monkeypatch.setattr(WhisperSTT, "_detect_language", lambda self, path: "en")
    engine.transcribe("clip.wav")
    assert model.kwargs["language"] == "en" and "initial_prompt" not in model.kwargs  # the hint is French-only
    monkeypatch.setattr(WhisperSTT, "_detect_language", lambda self, path: None)
    engine.transcribe("clip.wav")
    assert "language" not in model.kwargs  # detection failed: Whisper decides


def test_detect_language_picks_the_best_supported_language(monkeypatch: pytest.MonkeyPatch) -> None:
    import whisper

    class Dims:
        n_mels = 80

    class Mel:
        def to(self, device: Any) -> "Mel":
            return self

    class Detector(FakeModel):
        dims, device = Dims(), "cpu"

        def detect_language(self, mel: Any) -> tuple[Any, dict[str, float]]:
            return None, {"he": 0.6, "fr": 0.25, "en": 0.1, "ar": 0.05}  # Hebrew is not offered

    monkeypatch.setattr(whisper, "load_audio", lambda path: [0.0])
    monkeypatch.setattr(whisper, "pad_or_trim", lambda audio: audio)
    monkeypatch.setattr(whisper, "log_mel_spectrogram", lambda audio, n_mels: Mel())
    assert make(Detector({}))._detect_language("clip.wav") == "fr"


def test_transcribe_wraps_model_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "ffmpeg.exe")
    with pytest.raises(STTError):
        make(FakeModel(RuntimeError("corrupt audio"))).transcribe("clip.wav")


def test_transcribe_needs_ffmpeg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(STTError, match="ffmpeg"):
        make(FakeModel({"text": "x", "language": "fr"})).transcribe("clip.wav")


def test_model_cache_check_follows_the_cache_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert not stt.model_is_cached("base")
    (tmp_path / "whisper").mkdir()
    (tmp_path / "whisper" / "base.pt").write_bytes(b"x")
    assert stt.model_is_cached("base")
