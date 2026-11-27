"""Voice endpoints: speech-to-text (Whisper), text-to-speech (gTTS) and the LiveKit room token for browser calls."""

import logging
import shutil
import uuid
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from app.core.config import get_settings
from app.core.constants import DEMO_ORG_ID
from app.core.dependencies import OrgContext, get_public_context
from app.core.ratelimit import RateLimiter  # noqa: F401 - also importable from here
from app.integrations.stt import STTError, WhisperSTT, get_whisper_stt, model_is_cached, whisper_installed
from app.integrations.tts import GTTSService, TTSError, get_tts_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/voice", tags=["voice"])

TEMP_DIR = Path(__file__).resolve().parents[3] / "data" / "temp"
ALLOWED_SUFFIXES = {".wav", ".mp3", ".webm", ".ogg", ".m4a"}
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # ~5 minutes of 16 kHz WAV; the endpoint is CPU-heavy, keep it bounded
MAX_TTS_CHARS = 500  # gTTS limit
SESSION_ID_PATTERN = r"^(?:[A-Za-z0-9-]|_[A-Za-z0-9-])*_?$"  # letters, digits, "-" and single "_" (never "__"); 1-128 characters (see the Query)  # chat session ids are UUIDs; the id becomes (part of) the LiveKit room name, so keep it tame
# "__" is reserved: a room of an organization other than the demo is "<org id>__<session id>", and no session id may contain it,
# so nobody can pick a session id that lands in another organization's room.
ORG_ROOM_SEPARATOR = "__"
TOKEN_RATE_LIMIT = 10  # tokens per client per window: every token can start a voice agent job, which costs STT, LLM and TTS
TOKEN_RATE_WINDOW_SECONDS = 60.0


token_limiter = RateLimiter(TOKEN_RATE_LIMIT, TOKEN_RATE_WINDOW_SECONDS)


def _configured(value: str | None) -> bool:
    """A real value, not empty and not an .env.example placeholder."""
    value = (value or "").strip()
    return bool(value) and not value.lower().startswith(("your-", "change-me"))


class VoiceTokenResponse(BaseModel):
    """Everything the browser needs to join the voice room."""

    token: str
    url: str  # the LiveKit server (wss://...)
    room: str  # = the chat session id, so voice and text share one conversation
    identity: str
    expires_in: int  # seconds the token can still be used to join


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


@router.get("/token", response_model=VoiceTokenResponse)
async def voice_token(
    request: Request, session_id: str = Query(..., min_length=1, max_length=128, pattern=SESSION_ID_PATTERN), ctx: OrgContext = Depends(get_public_context),
) -> VoiceTokenResponse:
    """A short-lived LiveKit token for room `session_id`: the browser publishes its microphone and plays the agent's voice.

    The token can only join that one room, publish the microphone (no camera, screen or data) and subscribe. The room is created
    on the first join and the voice agent is dispatched to it automatically."""
    settings = get_settings()
    if not all(_configured(v) for v in (settings.livekit_url, settings.livekit_api_key, settings.livekit_api_secret)):
        raise HTTPException(503, "Voice calls are not configured")
    if not token_limiter.allow(request.client.host if request.client else "unknown"):
        raise HTTPException(429, "Too many voice calls, try again in a minute")
    try:
        from livekit import api
    except ImportError as exc:
        logger.error("livekit-api is not installed")
        raise HTTPException(503, "Voice calls are not available") from exc
    room = session_id if ctx.org_id == DEMO_ORG_ID else f"{ctx.org_id}{ORG_ROOM_SEPARATOR}{session_id}"
    identity = f"web-{uuid.uuid4().hex[:12]}"
    ttl = max(settings.voice_token_ttl_seconds, 60)
    token = (
        api.AccessToken(settings.livekit_api_key, settings.livekit_api_secret)
        .with_identity(identity)
        .with_name("Customer")
        .with_ttl(timedelta(seconds=ttl))
        .with_grants(api.VideoGrants(
            room_join=True, room=room, can_publish=True, can_subscribe=True, can_publish_data=False,
            can_publish_sources=["microphone"],
        ))
        .to_jwt()
    )
    return VoiceTokenResponse(token=token, url=str(settings.livekit_url), room=room, identity=identity, expires_in=ttl)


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
