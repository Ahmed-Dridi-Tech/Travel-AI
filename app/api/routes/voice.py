"""Voice endpoints: speech-to-text (Whisper) and text-to-speech (gTTS)."""

import logging
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from app.core.config import get_settings
from app.integrations.stt import STTError, WhisperSTT, get_whisper_stt, model_is_cached, whisper_installed
from app.integrations.tts import GTTSService, TTSError, get_tts_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"])

TEMP_DIR = Path(__file__).resolve().parents[3] / "data" / "temp"
ALLOWED_SUFFIXES = {".wav", ".mp3", ".webm", ".ogg", ".m4a"}
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # ~5 minutes of 16 kHz WAV; the endpoint is CPU-heavy, keep it bounded
MAX_TTS_CHARS = 500  # gTTS limit


class TranscribeResponse(BaseModel):
    """What Whisper heard and the language it detected."""

    text: str
    whisper_language: str


class SynthesizeRequest(BaseModel):
    """Text to speak, in one of fr, en, ar, tun_ar, tun_lat (anything else is spoken in French)."""

    text: str = Field(max_length=MAX_TTS_CHARS)
    language: str = "fr"

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be empty")
        return value.strip()


def get_stt() -> WhisperSTT:
    """Dependency returning the shared Whisper model (loads it on first use; overridable in tests)."""
    try:
        return get_whisper_stt()
    except STTError as exc:
        logger.warning("Whisper unavailable: %s", exc)
        raise HTTPException(503, "Speech recognition is unavailable") from exc


def get_tts() -> GTTSService:
    """Dependency returning the TTS service (overridable in tests)."""
    return get_tts_service()


@router.post("/transcribe", response_model=TranscribeResponse)
async def transcribe(file: UploadFile = File(...), stt: WhisperSTT = Depends(get_stt)) -> TranscribeResponse:
    """Transcribe an uploaded recording (wav, mp3, webm...). The temp file is always deleted."""
    data = await file.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Audio file too large (10 MB maximum)")
    if not data:
        raise HTTPException(422, "Audio file is empty")
    suffix = Path(file.filename or "").suffix.lower()
    path = TEMP_DIR / f"{uuid.uuid4().hex}{suffix if suffix in ALLOWED_SUFFIXES else '.wav'}"  # never trust the client's name
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    try:
        result = await run_in_threadpool(stt.transcribe, str(path))
    except STTError as exc:
        logger.warning("Transcription failed: %s", exc)
        raise HTTPException(422, "Could not transcribe the audio") from exc
    finally:
        path.unlink(missing_ok=True)
    return TranscribeResponse(text=result.text, whisper_language=result.language)


@router.post("/synthesize")
async def synthesize(request: SynthesizeRequest, tts: GTTSService = Depends(get_tts)) -> Response:
    """Speak `text` and return MP3 bytes (audio/mpeg)."""
    try:
        audio = await run_in_threadpool(tts.synthesize, request.text, request.language)
    except TTSError as exc:
        logger.warning("Synthesis failed: %s", exc)
        raise HTTPException(502, "Speech synthesis is unavailable") from exc
    return Response(content=audio, media_type="audio/mpeg")


@router.get("/health")
async def voice_health() -> dict[str, str]:
    """Readiness without loading anything: 'ready', 'downloading' (model not on disk yet) or 'unavailable'."""
    if not whisper_installed():
        whisper = "unavailable"
    elif shutil.which("ffmpeg") is None:
        whisper = "ffmpeg_missing"
    elif get_whisper_stt.cache_info().currsize or model_is_cached(get_settings().whisper_model):
        whisper = "ready"
    else:
        whisper = "downloading"  # first transcription fetches the model
    try:
        import gtts  # noqa: F401

        tts = "ready"
    except ImportError:
        tts = "unavailable"
    return {"whisper": whisper, "tts": tts}
