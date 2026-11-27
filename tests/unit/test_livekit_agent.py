"""LiveKit voice agent: the glue around Rihla's orchestrator, tested without LiveKit Cloud, a microphone or the network."""

import io
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("livekit.agents")

from livekit import rtc  # noqa: E402
from livekit.agents import APIConnectionError, AgentSession, stt  # noqa: E402

from app.voice_agent import livekit_agent as la  # noqa: E402


@pytest.fixture(autouse=True)
def empty_voice_cache() -> None:
    la._VOICE_CACHE.clear()  # rendered sentences are kept between calls: tests must not see each other's
    la._WARMED = False


# ------------------------------------------------------------------ pure helpers
def test_spoken_text_strips_markdown_and_keeps_it_short() -> None:
    assert la.spoken_text("**Mardi** : 23 °C\n- *peu* nuageux") == "Mardi : 23 °C peu nuageux"
    long = "Une phrase assez longue pour le test. " * 40
    spoken = la.spoken_text(long)
    assert len(spoken) <= la.SPOKEN_LIMIT and spoken.endswith(".")
    assert len(la.spoken_text("x" * 900)) <= la.SPOKEN_LIMIT  # no sentence end and no space: hard cut


@pytest.mark.parametrize(
    ("reply_language", "voice"),
    [("fr", "fr"), ("en", "en"), ("ar", "ar"), ("tun_ar", "ar"), ("tun_lat", "fr"), ("unknown", "fr"), ("de", "fr")],
)
def test_the_voice_follows_the_language_of_the_answer(reply_language: str, voice: str) -> None:
    assert la.tts_language(reply_language) == voice


@pytest.mark.parametrize(("value", "expected"), [("abc123", "abc123"), ("", None), ("   ", None), ("your-key", None), ("change-me", None), ("<key>", None)])
def test_env_key_ignores_empty_values_and_example_placeholders(monkeypatch: pytest.MonkeyPatch, value: str, expected: str | None) -> None:
    monkeypatch.setenv("SOME_KEY", value)
    assert la.env_key("SOME_KEY") == expected
    monkeypatch.delenv("SOME_KEY")
    assert la.env_key("SOME_KEY") is None


# ------------------------------------------------------------------ the brain
async def test_http_brain_calls_the_chat_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"response": "Il fait 22 °C.", "language": "tun_lat", "intent": "weather", "tool_used": "get_weather"})

    brain = la.HttpBrain("https://api.example.com/", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    reply = await brain.reply("météo Tozeur", "voice-room-1")
    assert str(seen[0].url) == "https://api.example.com/api/v1/chat"
    assert seen[0].read() == b'{"session_id":"voice-room-1","message":"m\xc3\xa9t\xc3\xa9o Tozeur"}'
    assert (reply.text, reply.language, reply.intent, reply.tool_used) == ("Il fait 22 °C.", "tun_lat", "weather", "get_weather")


async def test_http_brain_raises_on_server_errors() -> None:
    brain = la.HttpBrain("http://x", client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    with pytest.raises(httpx.HTTPStatusError):
        await brain.reply("bonjour", "voice-x")


def test_brain_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RIHLA_API_URL", "https://api.example.com")
    assert isinstance(la.make_brain("http"), la.HttpBrain) and isinstance(la.make_brain("local"), la.LocalBrain)
    monkeypatch.setenv("VOICE_BRAIN", "http")
    assert isinstance(la.make_brain(), la.HttpBrain)
    with pytest.raises(ValueError):
        la.make_brain("nonsense")


def test_the_cloud_brain_never_imports_the_app_package() -> None:
    """The LiveKit Cloud image holds only this folder: importing `app` must stay inside the local brain."""
    source = Path(la.__file__).read_text(encoding="utf-8")
    top_level = [line for line in source.splitlines() if line.startswith(("import app", "from app"))]
    assert top_level == []


# ------------------------------------------------------------------ the agent
class FakeBrain:
    def __init__(self, reply: la.ReplyResult | Exception) -> None:
        self.result, self.calls = reply, []

    async def reply(self, text: str, session_id: str) -> la.ReplyResult:
        self.calls.append((text, session_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeVoice:
    def __init__(self) -> None:
        self.language: str | None = None

    def update_options(self, *, language: str) -> None:
        self.language = language


async def run_turn(brain: FakeBrain, voice: FakeVoice, user_input: str) -> str:
    async with AgentSession() as session:
        await session.start(la.RihlaVoiceAgent(brain, voice, "voice-room-7"))  # type: ignore[arg-type]
        result = await session.run(user_input=user_input)
    said = [e.item.text_content for e in result.events if getattr(getattr(e, "item", None), "role", None) == "assistant"]
    return said[0]


async def test_every_sentence_goes_to_the_orchestrator_and_the_answer_is_spoken() -> None:
    brain, voice = FakeBrain(la.ReplyResult("**Voici** la météo.", "ar", "weather", "get_weather")), FakeVoice()
    assert await run_turn(brain, voice, "météo Djerba") == "Voici la météo."  # markdown removed before speaking
    assert brain.calls == [("météo Djerba", "voice-room-7")]
    assert voice.language == "ar"  # the voice switches to the language of the answer


async def test_a_brain_failure_gives_a_spoken_apology_not_a_dead_call() -> None:
    brain, voice = FakeBrain(RuntimeError("database down")), FakeVoice()
    assert await run_turn(brain, voice, "bonjour") == la.FALLBACK_REPLY
    assert voice.language == "fr"  # the apology is French, so the voice is too


def test_last_user_text_reads_the_latest_customer_sentence() -> None:
    from livekit.agents import llm

    ctx = llm.ChatContext()
    ctx.add_message(role="user", content="météo Djerba")
    ctx.add_message(role="assistant", content="Il fait 22 °C.")
    ctx.add_message(role="user", content="  et demain ?  ")
    assert la.last_user_text(ctx) == "et demain ?"
    assert la.last_user_text(llm.ChatContext()) == ""


def test_the_placeholder_llm_is_never_a_real_model() -> None:
    llm_stub = la._BrainLLM()
    assert llm_stub.model == "rihla-orchestrator"
    with pytest.raises(NotImplementedError):
        llm_stub.chat(chat_ctx=None)  # type: ignore[arg-type]


# ------------------------------------------------------------------ speech to text: local Whisper
class FakeWhisper:
    def __init__(self, error: Exception | None = None) -> None:
        self.error, self.paths = error, []

    def transcribe(self, path: str) -> Any:
        self.paths.append(Path(path))
        assert Path(path).exists()  # the recording is on disk while Whisper reads it
        if self.error:
            raise self.error

        class Result:
            text, language = "météo Djerba", "fr"

        return Result()


def audio(seconds: float = 0.5, rate: int = 16000) -> rtc.AudioFrame:
    samples = int(seconds * rate)
    return rtc.AudioFrame(data=bytes(samples * 2), sample_rate=rate, num_channels=1, samples_per_channel=samples)


async def test_whisper_stt_returns_the_text_and_the_detected_language() -> None:
    engine = FakeWhisper()
    event = await la.WhisperSTT(engine)._recognize_impl([audio(0.3), audio(0.2)])
    assert event.type == stt.SpeechEventType.FINAL_TRANSCRIPT
    assert (event.alternatives[0].text, str(event.alternatives[0].language)) == ("météo Djerba", "fr")
    assert not engine.paths[0].exists()  # the temporary recording is deleted


async def test_whisper_failure_becomes_a_livekit_error_and_still_cleans_up() -> None:
    engine = FakeWhisper(error=RuntimeError("ffmpeg missing"))
    with pytest.raises(APIConnectionError):
        await la.WhisperSTT(engine)._recognize_impl(audio())
    assert not engine.paths[0].exists()


def test_whisper_stt_is_not_streaming_so_it_is_wrapped_with_vad(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICE_STT", "whisper")
    wrapped = la.build_stt(object())  # type: ignore[arg-type]
    assert isinstance(wrapped, stt.StreamAdapter) and wrapped.capabilities.streaming  # the adapter streams, Whisper recognises


# ------------------------------------------------------------------ text to speech: gTTS
def make_mp3() -> bytes:
    import av
    import numpy as np

    buffer = io.BytesIO()
    with av.open(buffer, "w", format="mp3") as container:
        stream = container.add_stream("mp3", rate=24000)
        stream.layout = "mono"
        frame = av.AudioFrame.from_ndarray(np.zeros((1, 12000), dtype=np.int16), format="s16", layout="mono")
        frame.sample_rate = 24000
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buffer.getvalue()


async def test_gtts_voice_produces_audio_in_the_current_language(monkeypatch: pytest.MonkeyPatch) -> None:
    gtts = pytest.importorskip("gtts")
    mp3, calls = make_mp3(), []

    class FakeGTTS:
        def __init__(self, text: str, lang: str, slow: bool) -> None:
            calls.append((text, lang, slow))

        def write_to_fp(self, fp: Any) -> None:
            fp.write(mp3)

    monkeypatch.setattr(gtts, "gTTS", FakeGTTS)
    voice = la.GTTSVoice()
    samples = 0
    for language, text in [("fr", "Bonjour"), ("ar", "مرحبا")]:
        voice.update_options(language=language)
        async with voice.synthesize(text) as stream:
            async for chunk in stream:
                samples += chunk.frame.samples_per_channel
                assert chunk.frame.sample_rate == 24000
    assert samples > 20000 and calls == [("Bonjour", "fr", False), ("مرحبا", "ar", False)]


async def test_gtts_failure_becomes_a_livekit_error(monkeypatch: pytest.MonkeyPatch) -> None:
    gtts = pytest.importorskip("gtts")

    class Broken:
        def __init__(self, **kwargs: Any) -> None:
            pass

        def write_to_fp(self, fp: Any) -> None:
            raise OSError("no internet")

    monkeypatch.setattr(gtts, "gTTS", lambda **kwargs: Broken())
    voice = la.GTTSVoice()
    with pytest.raises(APIConnectionError):
        async with voice.synthesize("Bonjour", conn_options=la.APIConnectOptions(max_retry=0)) as stream:
            async for _ in stream:
                pass


@pytest.mark.parametrize(("env", "engine"), [({"VOICE_TTS": "gtts"}, "GTTSVoice"), ({}, "GTTSVoice"), ({"CARTESIA_API_KEY": "sk-test", "VOICE_TTS": "cartesia"}, "TTS")])
def test_tts_selection(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], engine: str) -> None:
    for name in ("VOICE_TTS", "CARTESIA_API_KEY", "CARTESIA_VOICE_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert type(la.build_tts()).__name__ == engine


def test_cartesia_is_picked_automatically_when_its_key_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VOICE_TTS", raising=False)
    monkeypatch.setenv("CARTESIA_API_KEY", "sk-test")
    voice = la.build_tts()
    assert voice.provider == "Cartesia" or type(voice).__module__.startswith("livekit.plugins.cartesia")
    la.set_voice_language(voice, "tun_ar")  # Cartesia has an Arabic voice: the dialect is spoken as Arabic
    assert str(voice._opts.language) == "ar"


def test_tts_and_stt_reject_unknown_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICE_TTS", "robot")
    monkeypatch.setenv("VOICE_STT", "robot")
    with pytest.raises(ValueError):
        la.build_tts()
    with pytest.raises(ValueError):
        la.build_stt(object())  # type: ignore[arg-type]


def test_deepgram_and_cartesia_stt_are_available_for_the_cloud_image(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VOICE_STT", "deepgram")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "dg-test")
    assert type(la.build_stt(object())).__module__.startswith("livekit.plugins.deepgram")  # type: ignore[arg-type]
    monkeypatch.setenv("VOICE_STT", "cartesia")
    monkeypatch.setenv("CARTESIA_API_KEY", "sk-test")
    assert type(la.build_stt(object())).__module__.startswith("livekit.plugins.cartesia")  # type: ignore[arg-type]


def test_livekit_plugins_are_imported_on_the_main_thread_only() -> None:
    """On Windows every call runs in a worker thread, and LiveKit refuses plugin registration there
    ("Plugins must be registered on the main thread"): a plugin imported inside a function breaks every call."""
    source = Path(la.__file__).read_text(encoding="utf-8")
    nested = [line for line in source.splitlines() if line.startswith((" ", "	")) and "from livekit.plugins" in line]
    assert nested == [] and "from livekit.plugins import cartesia, deepgram, silero" in source


def test_plugins_load_from_a_worker_thread_without_registering(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setenv("VOICE_TTS", "gtts")

    async def in_thread() -> str:
        return await asyncio.to_thread(lambda: type(la.build_tts()).__name__)  # what prewarm/entrypoint do on Windows

    assert asyncio.run(in_thread()) == "GTTSVoice"


# ------------------------------------------------------------------ worker and command line
def test_worker_waits_long_enough_for_the_models_to_load() -> None:
    assert la.server.setup_fnc is la.prewarm
    assert la.server._initialize_process_timeout >= 120  # the NLP models need 20-45 s; LiveKit's default is 10 s


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(la, "load_env", lambda: None)  # main() would otherwise copy the developer's .env into os.environ


def test_importing_the_agent_does_not_touch_the_environment() -> None:
    import subprocess

    code = "import os, app.voice_agent.livekit_agent; print(os.environ.get('ANTHROPIC_API_KEY') is None)"
    env = {k: v for k, v in __import__("os").environ.items() if k != "ANTHROPIC_API_KEY"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert out.stdout.strip().splitlines()[-1] == "True", out.stderr[-500:]


def test_load_env_reads_the_dotenv_without_overriding_the_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("RIHLA_TEST_A=from-file\nRIHLA_TEST_B=from-file\n", encoding="utf-8")
    monkeypatch.undo()  # drop the autouse stub for this test
    monkeypatch.setattr(la, "_ROOT", tmp_path / "root")  # never read the developer's real .env here
    monkeypatch.setattr(la, "_HERE", tmp_path / "here")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RIHLA_TEST_B", "from-shell")
    monkeypatch.delenv("RIHLA_TEST_A", raising=False)
    la.load_env()
    import os

    assert os.environ["RIHLA_TEST_A"] == "from-file" and os.environ["RIHLA_TEST_B"] == "from-shell"
    monkeypatch.delenv("RIHLA_TEST_A")


@pytest.mark.parametrize("command", ["dev", "start"])
def test_dev_and_start_explain_missing_livekit_keys(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(sys, "argv", ["livekit_agent", command])
    with pytest.raises(SystemExit) as stop:
        la.main()
    assert "LIVEKIT_URL" in str(stop.value) and "LIVEKIT_API_SECRET" in str(stop.value)


def test_console_mode_needs_no_livekit_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    monkeypatch.setattr(la.cli, "run_app", lambda server: ran.append("run"))
    for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(sys, "argv", ["livekit_agent", "console"])
    la.main()
    assert ran == ["run"]


def test_the_brain_is_never_called_speculatively() -> None:
    """LiveKit's preemptive generation would run the orchestrator up to 3 times per turn: duplicate inquiries."""
    assert la.TURN_HANDLING["preemptive_generation"] == {"enabled": False}
    assert la.TURN_HANDLING["endpointing"]["min_delay"] >= 0.5 and la.TURN_HANDLING["turn_detection"] == "vad"


async def test_the_session_accepts_the_turn_handling_options() -> None:
    from livekit.agents import AgentSession

    session = AgentSession(turn_handling=la.TURN_HANDLING)  # type: ignore[arg-type]
    assert session.options.preemptive_generation["enabled"] is False
    await session.aclose()


def test_the_warmed_whisper_engine_is_the_one_used_in_calls() -> None:
    engine = FakeWhisper()
    adapter = la.build_stt(object(), engine)  # type: ignore[arg-type]
    assert adapter._stt._engine is engine  # no model load on the first sentence


def test_the_conversation_of_a_call_is_the_chat_session_named_by_the_room() -> None:
    session = "550e8400-e29b-41d4-a716-446655440000"
    assert la.chat_session_id(session) == session  # the web app names the room after the chat session: voice and text share a conversation
    assert la.chat_session_id("playground-AbC123") == "playground-AbC123"  # any other room gets one of its own
    assert len(la.chat_session_id("x" * 300)) == 128  # the column holds 128 characters


# ------------------------------------------------------------------ warm-up: the first real call must not pay for lazy start-up work
class _FakeWhisper:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[int, int, int]] = []
        self.error = error

    def transcribe(self, path: str) -> Any:
        import wave

        if path.endswith(".mp3"):  # the pre-rendered greeting
            assert Path(path).read_bytes() == b"mp3-bytes"
            self.calls.append((0, 0, 0))
        else:
            with wave.open(path, "rb") as wav:
                self.calls.append((wav.getframerate(), wav.getnframes(), wav.getnchannels()))
        if self.error:
            raise self.error
        return None


def _proc(whisper: Any = None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(userdata={"whisper": whisper} if whisper is not None else {})


@pytest.fixture
def no_network_tts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """gTTS replaced by a fake that records what would have gone to Google; the voice cache starts empty."""
    rendered: list[tuple[str, str]] = []

    class FakeGTTS:
        def __init__(self, text: str, lang: str, slow: bool = False) -> None:
            rendered.append((lang, text))

        def write_to_fp(self, fp: Any) -> None:
            fp.write(b"mp3-bytes")

    import gtts

    monkeypatch.setattr(gtts, "gTTS", FakeGTTS)
    monkeypatch.setattr(la, "_VOICE_CACHE", {})
    monkeypatch.delenv("VOICE_TTS", raising=False)
    monkeypatch.setattr(la, "env_key", lambda name: None)
    return rendered


def test_the_warmup_runs_a_silent_tenth_of_a_second_through_whisper_and_says_so(
    caplog: pytest.LogCaptureFixture, no_network_tts: list[tuple[str, str]]
) -> None:
    whisper = _FakeWhisper()
    with caplog.at_level("INFO", logger="rihla.voice"):
        la.warmup(_proc(whisper))
    assert whisper.calls[0] == (16000, 1600, 1)  # 0.1 s of mono silence
    assert len(whisper.calls) == 2  # then the greeting's real speech, which runs the whole decoding path
    assert any("warmup complete" in r.getMessage() for r in caplog.records)


def test_a_failing_silent_pass_never_breaks_the_worker(caplog: pytest.LogCaptureFixture, no_network_tts: list[tuple[str, str]]) -> None:
    with caplog.at_level("INFO", logger="rihla.voice"):
        la.warmup(_proc(_FakeWhisper(RuntimeError("boom"))))
    assert any("warmup complete" in r.getMessage() for r in caplog.records)


def test_without_local_whisper_the_warmup_still_completes(caplog: pytest.LogCaptureFixture, no_network_tts: list[tuple[str, str]]) -> None:
    with caplog.at_level("INFO", logger="rihla.voice"):
        la.warmup(_proc())
    assert any("warmup complete" in r.getMessage() for r in caplog.records)


def test_the_greeting_is_rendered_once_then_served_from_memory(no_network_tts: list[tuple[str, str]]) -> None:
    la.warmup(_proc())
    assert no_network_tts == [("fr", la.GREETING)]
    assert la.render_speech(la.GREETING, "fr") == b"mp3-bytes" and la.render_speech(la.GREETING, "fr") == b"mp3-bytes"
    assert no_network_tts == [("fr", la.GREETING)]  # every call after the warm-up skips the Google round trip
    la.render_speech(la.GREETING, "en")
    assert len(no_network_tts) == 2  # another language is another sentence


def test_long_answers_are_not_kept_in_memory(no_network_tts: list[tuple[str, str]]) -> None:
    la.render_speech("x" * 300, "fr")
    la.render_speech("x" * 300, "fr")
    assert len(no_network_tts) == 2


def test_an_offline_start_only_skips_the_greeting_prerender(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
                                                            no_network_tts: list[tuple[str, str]]) -> None:
    def offline(*_: Any, **__: Any) -> bytes:
        raise OSError("no network")

    monkeypatch.setattr(la, "render_speech", offline)
    with caplog.at_level("INFO", logger="rihla.voice"):
        la.warmup(_proc())
    assert any("warmup complete" in r.getMessage() for r in caplog.records)


def test_another_voice_provider_has_no_greeting_to_prerender(monkeypatch: pytest.MonkeyPatch, no_network_tts: list[tuple[str, str]]) -> None:
    monkeypatch.setenv("VOICE_TTS", "cartesia")
    la.warmup(_proc())
    assert no_network_tts == []


async def test_the_http_brain_opens_its_connection_to_the_api_before_the_first_sentence() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"status": "ok"})

    brain = la.HttpBrain("http://api.test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await brain.warm_connections()
    assert seen == ["/health"]


async def test_connection_warming_never_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    await la.HttpBrain("http://api.test", client=httpx.AsyncClient(transport=httpx.MockTransport(handler))).warm_connections()
    await la.LocalBrain().warm_connections()  # nothing loaded yet: nothing to warm, no error


def test_the_warmup_runs_once_per_worker_even_when_several_job_threads_start(no_network_tts: list[tuple[str, str]]) -> None:
    import threading

    whisper = _FakeWhisper()
    threads = [threading.Thread(target=la.warmup, args=(_proc(whisper),)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(whisper.calls) == 2 and len(no_network_tts) == 1  # one silent pass + one speech pass, never two at once
