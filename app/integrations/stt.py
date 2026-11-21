"""Speech-to-text with OpenAI Whisper, run locally (no API cost). Needs the ffmpeg binary on PATH."""

import logging
import os
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = ("fr", "en", "ar")  # Tunisian dialect is transcribed as Arabic
# Vocabulary hint for the base model, which garbles Tunisian place names ("Djerba" -> "GERBA") without it.
FRENCH_PROMPT = "Rihla, assistant voyage en Tunisie : météo, Djerba, Sousse, Tozeur, Hammamet, Tunis, vol, hôtel."


class STTError(Exception):
    """Transcription is impossible (Whisper or ffmpeg missing, unreadable audio)."""


@dataclass
class TranscriptionResult:
    """What Whisper heard."""

    text: str
    language: str  # Whisper's detected language code, e.g. 'fr', 'ar', 'en'
    confidence: float | None  # Whisper gives no simple per-segment confidence


def whisper_installed() -> bool:
    """True when the openai-whisper package can be imported (without loading any model)."""
    import importlib.util

    return importlib.util.find_spec("whisper") is not None


def model_is_cached(model_size: str) -> bool:
    """True when Whisper's checkpoint is already on disk, so loading it will not trigger a download."""
    cache = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "whisper"
    return (cache / f"{model_size}.pt").exists()


class WhisperSTT:
    """Wraps one loaded Whisper model; auto-detects the spoken language (multilingual input)."""

    def __init__(self, model_size: str = "base") -> None:
        if not whisper_installed():
            raise STTError("openai-whisper is not installed")
        import whisper

        self.model_size = model_size
        self.model: Any = whisper.load_model(model_size)  # downloads to ~/.cache/whisper on first use

    def _detect_language(self, audio_path: str) -> str | None:
        """Whisper's language guess restricted to the languages Rihla serves. Unrestricted detection
        mislabels short clips ("météo Djerba" came back as Hebrew). None means: let Whisper decide."""
        try:
            import whisper

            audio = whisper.pad_or_trim(whisper.load_audio(audio_path))
            mel = whisper.log_mel_spectrogram(audio, n_mels=self.model.dims.n_mels).to(self.model.device)
            _, probs = self.model.detect_language(mel)
            return max(SUPPORTED_LANGUAGES, key=lambda code: probs.get(code, 0.0))
        except Exception:  # noqa: BLE001 - detection is an optimisation; transcription can still run
            logger.warning("Restricted language detection failed; falling back to Whisper's own", exc_info=True)
            return None

    def transcribe(self, audio_path: str) -> TranscriptionResult:
        """Transcribe an audio file (wav, mp3, webm...). Blocking: call it from a worker thread."""
        if shutil.which("ffmpeg") is None:
            raise STTError("ffmpeg was not found on PATH")
        options: dict[str, Any] = {"task": "transcribe", "fp16": False}  # fp16 is for GPUs
        language = self._detect_language(audio_path)
        if language:
            options["language"] = language
        if language == "fr":
            options["initial_prompt"] = FRENCH_PROMPT
        try:
            result = self.model.transcribe(audio_path, **options)
        except Exception as exc:  # noqa: BLE001 - corrupt/unsupported audio surfaces as various errors
            raise STTError(f"could not transcribe the audio ({type(exc).__name__})") from exc
        return TranscriptionResult(
            text=str(result["text"]).strip(), language=str(result.get("language") or "unknown"), confidence=None
        )


@lru_cache(maxsize=1)
def get_whisper_stt() -> WhisperSTT:
    """Process-wide Whisper model, loaded on first use and reused."""
    return WhisperSTT(get_settings().whisper_model)
