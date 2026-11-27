"""Rihla real-time voice agent (LiveKit Agents).

The agent only does audio: speech-to-text -> Rihla's existing brain -> text-to-speech. The brain is NOT
reimplemented: every turn is handed to `AgentOrchestrator.process` (NLP, intent, tools, multilingual replies),
either in-process ("local", development) or through the API's POST /api/v1/chat ("http", LiveKit Cloud).

Run next to uvicorn (see app/voice_agent/README.md):
    python -m app.voice_agent.livekit_agent dev        # connects to LiveKit Cloud, reload on change
    python -m app.voice_agent.livekit_agent start      # production mode
    python -m app.voice_agent.livekit_agent console    # talk to it with the local microphone, no LiveKit server

Settings (environment or the project's .env):
    LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET     LiveKit Cloud project
    VOICE_BRAIN   local | http         default: local when the `app` package is importable, else http
    RIHLA_API_URL                      the API for the http brain, default http://localhost:8000
    VOICE_STT     whisper | deepgram | cartesia      default: whisper (local), else deepgram, else cartesia
    VOICE_TTS     cartesia | gtts                    default: cartesia when CARTESIA_API_KEY is set, else gtts
    DEEPGRAM_API_KEY, CARTESIA_API_KEY, CARTESIA_VOICE_ID, VOICE_STT_LANGUAGE (cartesia STT only, default fr)
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import re
import sys
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterable

if sys.platform == "win32":  # psycopg's async mode (used by the local brain) cannot run on the default Proactor loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

logger = logging.getLogger("rihla.voice")

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[1]  # the repository root (in the LiveKit Cloud image the agent folder itself is the root)


def load_env() -> None:
    """LiveKit reads os.environ, not the app's .env: load it when the worker starts (never at import time, which would
    leak real keys into whatever imports this module, e.g. the test suite)."""
    for env_file in (_ROOT / ".env", _HERE / ".env", Path.cwd() / ".env"):
        if env_file.is_file():
            with contextlib.suppress(ImportError):
                from dotenv import load_dotenv

                load_dotenv(env_file, override=False)  # a variable already set in the shell wins


from livekit import rtc  # noqa: E402
from livekit.agents import (  # noqa: E402
    Agent,
    AgentServer,
    AgentSession,
    APIConnectionError,
    JobContext,
    JobProcess,
    cli,
    llm,
    stt,
    tts,
    utils,
)
from livekit.agents.language import LanguageCode  # noqa: E402
# Plugins register themselves on import, and LiveKit only allows that on the main thread: on Windows every call runs in a
# worker thread, so they must be imported here, never inside prewarm() or a function.
from livekit.plugins import cartesia, deepgram, silero  # noqa: E402
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, NotGivenOr  # noqa: E402

# ----------------------------------------------------------------------------------------------- settings
SPOKEN_LIMIT = 240  # characters: a spoken answer must stay short (300 characters of weather took 29 s to say)
# preemptive_generation is ON by default in LiveKit: it calls the LLM speculatively (up to 3 times per turn) before the
# caller has finished. Rihla's brain has side effects (inquiries, database rows, tokens), so every sentence must reach it once.
TURN_HANDLING: dict[str, Any] = {
    "turn_detection": "vad",
    "endpointing": {"min_delay": 0.7},  # people pause mid-sentence, especially when switching language
    "preemptive_generation": {"enabled": False},
}
GREETING = "Bonjour, je suis Rihla, votre assistante voyage. Comment puis-je vous aider ?"
FALLBACK_REPLY = "Désolée, j'ai un problème technique. Pouvez-vous répéter, s'il vous plaît ?"
FALLBACK_LANGUAGE = "fr"

# Rihla's language codes -> the code each TTS provider understands (Tunisian dialect has no voice of its own).
TTS_LANGUAGE = {"fr": "fr", "en": "en", "ar": "ar", "tun_ar": "ar", "tun_lat": "fr", "unknown": "fr"}  # Tunisian Latin is answered in French
_PLACEHOLDER = re.compile(r"^(your-|change-me|<)", re.IGNORECASE)


def env_key(name: str) -> str | None:
    """An API key from the environment; empty values and the placeholders of .env.example count as 'not set'."""
    value = (os.environ.get(name) or "").strip()
    return None if not value or _PLACEHOLDER.match(value) else value


def local_brain_available() -> bool:
    """True when the Rihla `app` package (orchestrator, NLP models, database) can be imported."""
    import importlib.util

    try:
        return importlib.util.find_spec("app.agent.orchestrator") is not None
    except (ImportError, ValueError):
        return False


def spoken_text(text: str, limit: int = SPOKEN_LIMIT) -> str:
    """The reply as it should be said: markdown symbols removed, at most `limit` characters (cut at a sentence end)."""
    plain = " ".join(re.sub(r"[*_`#>]+|^\s*[-•]\s+", " ", text, flags=re.MULTILINE).split())
    if len(plain) <= limit:
        return plain
    cut = plain[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?؟…]\s", cut)]
    return (cut[: ends[-1]] if ends else cut.rsplit(" ", 1)[0]).strip()


ORG_ROOM_SEPARATOR = "__"  # a room of an organization is "<org id>__<chat session id>" (see GET /api/v1/voice/token)


def split_room(room_name: str) -> tuple[str | None, str]:
    """(organization id or None, chat session id) of a room. Only a UUID before "__" counts as an organization."""
    org, separator, rest = room_name.partition(ORG_ROOM_SEPARATOR)
    if separator and re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", org):
        return org.lower(), rest[:128]
    return None, room_name[:128]


def chat_session_id(room_name: str) -> str:
    """The Rihla conversation of a call. The web app names the room after the chat session, so the voice turns land in the
    same conversation as the typed ones; any other room (e.g. the LiveKit Playground) simply gets a conversation of its own."""
    return split_room(room_name)[1]


def tts_language(reply_language: str) -> str:
    """Voice language for a reply language ('tun_ar' -> 'ar', 'tun_lat' -> 'fr', anything unknown -> 'fr')."""
    return TTS_LANGUAGE.get(reply_language, "fr")


# ----------------------------------------------------------------------------------------------- the brain
@dataclass
class ReplyResult:
    """One answer from Rihla's brain."""

    text: str
    language: str  # Rihla's code: fr, en, ar, tun_ar, tun_lat
    intent: str = ""
    tool_used: str = ""


class LocalBrain:
    """The existing orchestrator, called in-process: NLP, intent, tools and persistence stay exactly as in the API."""

    def __init__(self) -> None:
        self._orchestrator: Any = None
        self._engine: Any = None

    def warm(self) -> None:
        """Load the NLP models now (slow), not during the first call."""
        from app.agent.orchestrator import get_agent_orchestrator

        self._orchestrator = get_agent_orchestrator()
        # Everything below would otherwise be imported / built on the first sentence of the first call, freezing the audio
        # loop for seconds (measured: psycopg 3.2 s, TLS context 0.1 s).
        self._engine_for_this_loop()
        from app.integrations.exchange import get_exchange_service
        from app.integrations.weather import get_weather_service

        get_weather_service()
        get_exchange_service()
        # the first analysis initialises lazy parts of the NLP stack (spaCy, scikit-learn, fastText)
        self._orchestrator.nlp.analyze("Bonjour, je cherche un hôtel à Sousse du 1 au 10 décembre pour 2 personnes")

    async def warm_connections(self) -> None:
        """On the loop that will serve the call: open the LLM's TLS connection and the first database connection, so the
        customer's first sentence does not pay for them. Nothing is stored and one output token is spent."""
        from sqlalchemy import text

        from app.integrations.llm.base import LLMMessage

        if self._orchestrator is None:
            return
        async def database() -> None:
            async with self._engine_for_this_loop().connect() as connection:
                await connection.execute(text("SELECT 1"))

        async def llm() -> None:
            await self._orchestrator.llm.complete([LLMMessage("user", "ok")], system_prompt="Reply with ok.", max_tokens=1)

        await asyncio.gather(database(), llm(), return_exceptions=True)  # a warm-up never fails a call

    def _engine_for_this_loop(self) -> Any:
        # NullPool: a call may run on a different event loop than the one that built the engine (Windows threads).
        if self._engine is None:
            from sqlalchemy.ext.asyncio import create_async_engine
            from sqlalchemy.pool import NullPool

            from app.core.config import get_settings

            self._engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
        return self._engine

    async def reply(self, text: str, session_id: str, org_id: str | None = None) -> ReplyResult:
        import uuid

        from sqlalchemy.ext.asyncio import AsyncSession

        from app.core.constants import DEMO_ORG_ID
        from app.services.agent_runtime import resolve_agent

        if self._orchestrator is None:
            await asyncio.to_thread(self.warm)
        org = uuid.UUID(org_id) if org_id else DEMO_ORG_ID
        async with AsyncSession(self._engine_for_this_loop(), expire_on_commit=False) as db:
            resolved = await resolve_agent(db, org, None)  # the organization's published agent, like the text chat
            result = await self._orchestrator.process(
                text, session_id, db, industry=resolved.industry, org_id=org, agent_version=resolved.version
            )
            await db.commit()
        return ReplyResult(result.response_text, result.language, result.intent, result.tool_used)


    async def greeting(self, org_id: str | None = None) -> str | None:
        """What to say first on a call of an organization that published its own agent (its greeting), else None: the built-in
        greeting, whose audio is already warmed up."""
        import uuid

        from sqlalchemy.ext.asyncio import AsyncSession

        from app.core.constants import DEMO_ORG_ID
        from app.services.agent_runtime import resolve_agent

        org = uuid.UUID(org_id) if org_id else DEMO_ORG_ID
        if org == DEMO_ORG_ID:
            return None
        async with AsyncSession(self._engine_for_this_loop(), expire_on_commit=False) as db:
            resolved = await resolve_agent(db, org, None)
        return resolved.greeting if resolved.version is not None else None


class HttpBrain:
    """The same orchestrator behind POST /api/v1/chat: for the LiveKit Cloud container, which cannot import `app`."""

    def __init__(self, api_url: str, *, client: Any = None, timeout: float = 30.0) -> None:
        import httpx

        self._url = api_url.rstrip("/") + "/api/v1/chat"
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def warm_connections(self) -> None:
        """Open the connection to the API (TLS included) before the first sentence."""
        with contextlib.suppress(Exception):
            await self._client.get(self._url.removesuffix("/api/v1/chat") + "/health")

    async def reply(self, text: str, session_id: str, org_id: str | None = None) -> ReplyResult:
        # `org_id` is not sent: the API decides the organization from credentials, and this brain has none yet. Calls of an
        # organization through the HTTP brain (LiveKit Cloud image) are recorded under the demo organization until it
        # carries a per-organization API key.
        response = await self._client.post(self._url, json={"session_id": session_id, "message": text})
        response.raise_for_status()
        data = response.json()
        return ReplyResult(data["response"], data.get("language") or "fr", data.get("intent", ""), data.get("tool_used", ""))


def make_brain(kind: str | None = None) -> LocalBrain | HttpBrain:
    kind = (kind or os.environ.get("VOICE_BRAIN") or ("local" if local_brain_available() else "http")).lower()
    if kind == "local":
        return LocalBrain()
    if kind == "http":
        return HttpBrain(os.environ.get("RIHLA_API_URL") or "http://localhost:8000")
    raise ValueError(f"VOICE_BRAIN must be 'local' or 'http', got {kind!r}")


# ----------------------------------------------------------------------------------------------- speech to text
class WhisperSTT(stt.STT):
    """Rihla's local Whisper (app/integrations/stt.py) as a LiveKit STT: free, and the only choice here that detects
    French / English / Arabic on every utterance. Whisper is not streaming, so wrap it with `stt.StreamAdapter` + VAD."""

    def __init__(self, engine: Any = None) -> None:
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._engine = engine

    @property
    def model(self) -> str:
        return "whisper"

    @property
    def provider(self) -> str:
        return "local"

    def _whisper(self) -> Any:
        if self._engine is None:
            from app.integrations.stt import get_whisper_stt

            self._engine = get_whisper_stt()
        return self._engine

    async def _recognize_impl(
        self, buffer: Any, *, language: NotGivenOr[str] = NOT_GIVEN, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS
    ) -> stt.SpeechEvent:
        frame = rtc.combine_audio_frames(buffer)
        path = Path(tempfile.gettempdir()) / f"rihla-voice-{utils.shortuuid()}.wav"
        def write_wav() -> None:  # off the event loop: writing a few hundred KB there stalled the audio
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(frame.num_channels)
                wav.setsampwidth(2)
                wav.setframerate(frame.sample_rate)
                wav.writeframes(bytes(frame.data))

        await asyncio.to_thread(write_wav)
        try:
            result = await asyncio.to_thread(self._whisper().transcribe, str(path))  # blocking CPU work
        except Exception as exc:  # noqa: BLE001 - STTError or anything the model raises
            raise APIConnectionError(f"Whisper failed: {type(exc).__name__}") from exc
        finally:
            path.unlink(missing_ok=True)
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language=LanguageCode(result.language or "fr"), text=result.text, confidence=1.0)],
        )


def build_stt(vad: Any, whisper_engine: Any = None) -> stt.STT:
    """The configured speech-to-text. Local Whisper by default; Deepgram (French/English, no Arabic) or Cartesia
    (French or Arabic, fixed per session) when there is no local Whisper, e.g. in the LiveKit Cloud container."""
    choice = (os.environ.get("VOICE_STT") or "").lower()
    if not choice:
        choice = "whisper" if local_brain_available() else ("deepgram" if env_key("DEEPGRAM_API_KEY") else "cartesia")
    if choice == "whisper":
        return stt.StreamAdapter(stt=WhisperSTT(whisper_engine), vad=vad)
    if choice == "deepgram":
        return deepgram.STT(model="nova-3", language="multi", api_key=env_key("DEEPGRAM_API_KEY"))  # multi: French/English code-switching
    if choice == "cartesia":
        return cartesia.STT(language=os.environ.get("VOICE_STT_LANGUAGE") or "fr", api_key=env_key("CARTESIA_API_KEY"))
    raise ValueError(f"VOICE_STT must be whisper, deepgram or cartesia, got {choice!r}")


# ----------------------------------------------------------------------------------------------- text to speech
class GTTSVoice(tts.TTS):
    """Google TTS (free, no key) as a LiveKit TTS. French, English and Arabic; the language follows each reply."""

    def __init__(self, language: str = "fr") -> None:
        super().__init__(capabilities=tts.TTSCapabilities(streaming=False), sample_rate=24000, num_channels=1)
        self._language = language

    @property
    def model(self) -> str:
        return "gtts"

    @property
    def provider(self) -> str:
        return "google-translate"

    def update_options(self, *, language: str) -> None:
        self._language = language

    def synthesize(self, text: str, *, conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS) -> tts.ChunkedStream:
        return _GTTSStream(tts=self, input_text=text, conn_options=conn_options, language=self._language)


_VOICE_CACHE: dict[tuple[str, str], bytes] = {}  # (language, text) -> mp3: the greeting is the same on every call
_VOICE_CACHE_MAX = 64


def render_speech(text: str, language: str) -> bytes:
    """gTTS audio for a sentence (a network round trip of 0.5-2 s); repeated sentences come from memory."""
    key = (language, text)
    cached = _VOICE_CACHE.get(key)
    if cached is not None:
        return cached
    from gtts import gTTS

    buffer = io.BytesIO()
    gTTS(text=text, lang=language, slow=False).write_to_fp(buffer)
    audio = buffer.getvalue()
    if len(text) <= 200 and len(_VOICE_CACHE) < _VOICE_CACHE_MAX:
        _VOICE_CACHE[key] = audio
    return audio


class _GTTSStream(tts.ChunkedStream):
    def __init__(self, *, tts: GTTSVoice, input_text: str, conn_options: APIConnectOptions, language: str) -> None:
        super().__init__(tts=tts, input_text=input_text, conn_options=conn_options)
        self._language = language  # fixed when the sentence is submitted, so a later language change cannot re-voice it

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        try:
            audio = await asyncio.to_thread(render_speech, self._input_text, self._language)
        except Exception as exc:  # noqa: BLE001 - gTTS raises assorted network/parse errors
            raise APIConnectionError(f"gTTS failed: {type(exc).__name__}") from exc
        output_emitter.initialize(request_id=utils.shortuuid(), sample_rate=24000, num_channels=1, mime_type="audio/mpeg")
        output_emitter.push(audio)
        output_emitter.flush()


def build_tts() -> tts.TTS:
    """Cartesia (free tier; French, English and Arabic voices) when its key is set, otherwise gTTS."""
    choice = (os.environ.get("VOICE_TTS") or ("cartesia" if env_key("CARTESIA_API_KEY") else "gtts")).lower()
    if choice == "cartesia":
        kwargs: dict[str, Any] = {"model": "sonic-3", "language": "fr", "api_key": env_key("CARTESIA_API_KEY")}
        if os.environ.get("CARTESIA_VOICE_ID"):
            kwargs["voice"] = os.environ["CARTESIA_VOICE_ID"]
        return cartesia.TTS(**kwargs)
    if choice == "gtts":
        return GTTSVoice()
    raise ValueError(f"VOICE_TTS must be cartesia or gtts, got {choice!r}")


def set_voice_language(engine: tts.TTS, reply_language: str) -> None:
    """Make the next sentences come out in the language Rihla just answered in."""
    code = tts_language(reply_language)
    update = getattr(engine, "update_options", None)
    if update is not None:
        update(language=code)


# ----------------------------------------------------------------------------------------------- the agent
def last_user_text(chat_ctx: llm.ChatContext) -> str:
    """The customer's latest sentence (what the STT just transcribed)."""
    for item in reversed(chat_ctx.items):
        if getattr(item, "type", None) == "message" and getattr(item, "role", None) == "user":
            return (item.text_content or "").strip()
    return ""


class _BrainLLM(llm.LLM):
    """LiveKit refuses to run a turn without an LLM object, although `RihlaVoiceAgent.llm_node` replaces it.
    This placeholder is never called: the brain answers inside `llm_node`."""

    @property
    def model(self) -> str:
        return "rihla-orchestrator"

    @property
    def provider(self) -> str:
        return "rihla"

    def chat(self, *, chat_ctx: llm.ChatContext, **kwargs: Any) -> llm.LLMStream:
        raise NotImplementedError("answers are produced by RihlaVoiceAgent.llm_node, not by an LLM plugin")


class RihlaVoiceAgent(Agent):
    """LiveKit supplies audio in and out; the answer to every sentence comes from Rihla's own brain."""

    def __init__(self, brain: LocalBrain | HttpBrain, voice: tts.TTS, session_id: str, org_id: str | None = None) -> None:
        super().__init__(
            instructions="Rihla, travel assistant for Tunisian agencies. Answers come from the Rihla orchestrator.",
            llm=_BrainLLM(),
        )
        self._brain = brain
        self._voice = voice
        self._session_id = session_id
        self._org_id = org_id

    async def llm_node(
        self, chat_ctx: llm.ChatContext, tools: list[llm.Tool], model_settings: Any
    ) -> AsyncIterable[llm.ChatChunk | str]:
        text = last_user_text(chat_ctx)
        if not text:
            return
        try:
            reply = await (
                self._brain.reply(text, self._session_id, org_id=self._org_id) if self._org_id else self._brain.reply(text, self._session_id)
            )
        except Exception:  # noqa: BLE001 - the call must go on whatever happens to one answer
            logger.exception("Rihla brain failed for session %s", self._session_id)
            reply = ReplyResult(FALLBACK_REPLY, FALLBACK_LANGUAGE)
        logger.info("[%s] %r -> lang=%s intent=%s tool=%s", self._session_id, text, reply.language, reply.intent, reply.tool_used)
        set_voice_language(self._voice, reply.language)  # the voice speaks the language of the answer
        yield spoken_text(reply.text)


# ----------------------------------------------------------------------------------------------- worker
# The NLP models take 20-45 s to load. LiveKit keeps 8 idle job runners in `start` mode, each loading its own VAD: on one
# machine that saturates the CPU at start-up and delays the first call, so keep 2 ready (VOICE_IDLE_PROCESSES to change).
server = AgentServer(initialize_process_timeout=240.0, num_idle_processes=int(os.environ.get("VOICE_IDLE_PROCESSES") or 2))


_WARMUP_LOCK = threading.Lock()  # on Windows several job threads share one Whisper model, which cannot run two passes at once
_WARMED = False


def warmup(proc: JobProcess) -> None:
    """One silent pass through the parts that initialise lazily, so the first real call is not the one that pays:
    Whisper (0.1 s of silence), the NLP stack (in `brain.warm`), and the greeting's audio (gTTS, kept in memory).
    Each step is independent and a failure only costs the warm-up, never the worker. The LLM and database connections
    belong to the event loop of the call, so they are opened there (see `entrypoint`)."""
    global _WARMED
    with _WARMUP_LOCK:
        if _WARMED:
            logger.info("warmup complete (already warm)")
            return
        _warm_components(proc)
        _WARMED = True


def _warm_components(proc: JobProcess) -> None:
    started = time.perf_counter()
    whisper = proc.userdata.get("whisper")
    if whisper is not None:
        path = Path(tempfile.gettempdir()) / f"rihla-warmup-{utils.shortuuid()}.wav"
        try:
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(16000)
                wav.writeframes(bytes(3200))  # 0.1 s of silence
            whisper.transcribe(str(path))
        except Exception as exc:  # noqa: BLE001 - silence may be rejected or hallucinated on: the model is warm either way
            logger.info("warmup: silent Whisper pass ended with %s: %s (the model is loaded either way)", type(exc).__name__, exc)
        finally:
            path.unlink(missing_ok=True)
    if build_tts_name() == "gtts":
        try:
            greeting = render_speech(GREETING, tts_language(FALLBACK_LANGUAGE))
        except Exception as exc:  # noqa: BLE001 - offline at start-up: the greeting is rendered on the first call as before
            logger.warning("warmup: could not pre-render the greeting (%s)", type(exc).__name__)
        else:
            if whisper is not None:  # silence can end before decoding starts; real speech runs the whole path once
                speech = Path(tempfile.gettempdir()) / f"rihla-warmup-{utils.shortuuid()}.mp3"
                try:
                    speech.write_bytes(greeting)
                    whisper.transcribe(str(speech))
                except Exception as exc:  # noqa: BLE001
                    logger.info("warmup: speech pass ended with %s: %s", type(exc).__name__, exc)
                finally:
                    speech.unlink(missing_ok=True)
    logger.info("warmup complete (%.1f s)", time.perf_counter() - started)


def build_tts_name() -> str:
    return (os.environ.get("VOICE_TTS") or ("cartesia" if env_key("CARTESIA_API_KEY") else "gtts")).lower()


def prewarm(proc: JobProcess) -> None:
    """Runs once per worker process, before any call: load what is slow so the first caller does not wait."""
    proc.userdata["vad"] = silero.VAD.load()
    brain = make_brain()
    if isinstance(brain, LocalBrain):
        brain.warm()
    proc.userdata["brain"] = brain
    if (os.environ.get("VOICE_STT") or "whisper").lower() == "whisper" and local_brain_available():
        from app.integrations.stt import get_whisper_stt

        proc.userdata["whisper"] = get_whisper_stt()  # loads the model and imports numba/torch now, not mid-call
    warmup(proc)


server.setup_fnc = prewarm


@server.rtc_session()
async def entrypoint(ctx: JobContext) -> None:
    org_id, session_id = split_room(ctx.room.name)  # one Rihla conversation per room, in the room's organization; it shows up on the dashboard
    voice = build_tts()
    brain = ctx.proc.userdata["brain"]
    warming = asyncio.create_task(brain.warm_connections())  # runs while the session starts and the greeting plays
    session = AgentSession(
        stt=build_stt(ctx.proc.userdata["vad"], ctx.proc.userdata.get("whisper")),
        vad=ctx.proc.userdata["vad"],
        tts=voice,
        turn_handling=TURN_HANDLING,  # type: ignore[arg-type]
    )
    await session.start(agent=RihlaVoiceAgent(brain, voice, session_id, org_id), room=ctx.room)
    set_voice_language(voice, FALLBACK_LANGUAGE)
    greeting = GREETING
    if org_id and hasattr(brain, "greeting"):
        with contextlib.suppress(Exception):  # a greeting lookup must never keep the caller waiting or silent
            greeting = await asyncio.wait_for(brain.greeting(org_id), 3) or GREETING
    await session.say(greeting)
    await warming


def main() -> None:
    """Command line: `dev`, `start`, `console`, `connect`, `download-files` (LiveKit's own CLI)."""
    load_env()
    needs_cloud = len(sys.argv) > 1 and sys.argv[1] in {"dev", "start"}
    missing = [n for n in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET") if needs_cloud and not env_key(n)]
    if missing:
        sys.exit(f"Missing {', '.join(missing)}: add them to .env (LiveKit Cloud > Settings > Keys). `console` mode needs none.")
    cli.run_app(server)


if __name__ == "__main__":
    main()
