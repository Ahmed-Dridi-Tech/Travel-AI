"""Voice conversation page: microphone -> Whisper -> chat agent -> gTTS."""

import hashlib
import re
import uuid

import streamlit as st

from utils.api_client import APIError, TravelAIClient
from utils.labels import intent_label, language_label
from views.chat import _error_text, _show

STATE_KEYS = ("voice_session_id", "voice_exchanges", "voice_tts", "voice_language", "voice_intent")  # not voice_last_audio
HISTORY_SHOWN = 5
MAX_SPOKEN_CHARS = 500  # the API refuses longer text (gTTS limit)

_MARKDOWN = re.compile(r"[*_`#>]+|^\s*[-•]\s+", re.MULTILINE)
_SENTENCE_END = re.compile(r"[.!?؟…]\s")


def speech_text(text: str, limit: int = MAX_SPOKEN_CHARS) -> str:
    """Reply text prepared for the voice: no markdown symbols, at most `limit` characters (cut at a sentence end)."""
    plain = " ".join(_MARKDOWN.sub(" ", text).split())
    if len(plain) <= limit:
        return plain
    cut = plain[:limit]
    ends = [m.end() for m in _SENTENCE_END.finditer(cut)]
    return (cut[: ends[-1]] if ends else cut.rsplit(" ", 1)[0]).strip()


def _transcription_error(error: APIError) -> str:
    if error.kind in {"timeout", "connection"} or error.status_code == 503:
        return "Service indisponible, réessayez."
    return "La transcription a échoué, réessayez."


def _process(client: TravelAIClient, wav: bytes) -> None:
    """One voice turn. Every failure is shown and leaves the page usable for a retry."""
    state = st.session_state
    try:
        with st.spinner("🔄 Transcription en cours..."):
            heard = client.transcribe_audio(wav)
    except APIError as error:
        st.error(_transcription_error(error))
        return
    text = (heard.get("text") or "").strip()
    if not text:
        st.warning("Je n'ai rien entendu, réessayez en parlant plus près du micro.")
        return
    st.markdown(f"📝 **Vous avez dit :** {text}")

    try:
        with st.spinner("🤔 Rihla réfléchit..."):
            reply = client.send_message(state.voice_session_id, text)
    except APIError as error:
        st.error(_error_text(error))
        return
    answer, language = reply["response"], reply.get("language") or "unknown"
    state.voice_language, state.voice_intent = language, reply.get("intent")
    with st.chat_message("assistant"):
        _show(answer)

    state.voice_exchanges.append({"user": text, "rihla": answer})
    state.voice_tts = None
    try:
        with st.spinner("🔊 Synthèse vocale..."):
            audio = client.synthesize_speech(speech_text(answer), language)
    except APIError:
        st.warning("Synthèse vocale indisponible : la réponse reste disponible en texte.")  # never block the conversation
        return
    state.voice_tts = audio
    st.audio(audio, format="audio/mp3", autoplay=True)  # some browsers block autoplay; the player stays for a manual play


def _sidebar() -> None:
    state = st.session_state
    with st.sidebar:
        st.markdown("### Conversation vocale")
        st.write("**Langue détectée** : " + language_label(state.get("voice_language") or "unknown"))
        st.write("**Intention** : " + (intent_label(state.voice_intent) if state.get("voice_intent") else "—"))
        st.caption(f"Session : {state.voice_session_id}")
        if st.button("🗑️ Nouvelle conversation", width="stretch", key="voice_reset"):
            for key in STATE_KEYS:
                state.pop(key, None)
            st.rerun()


def render(client: TravelAIClient) -> None:
    """Draw the voice page and process a new recording (once per recording)."""
    state = st.session_state
    state.setdefault("voice_session_id", f"voice-{uuid.uuid4()}")
    state.setdefault("voice_exchanges", [])

    st.title("🎤 Rihla — Mode Vocal")
    st.caption("Parlez en français, anglais, arabe ou tunisien")

    try:
        from audiorecorder import audiorecorder
    except ImportError:
        st.error("Le micro n'est pas disponible : installez `streamlit-audiorecorder` (et ffmpeg).")
        _sidebar()
        return

    audio = audiorecorder("🎤 Appuyer pour parler", "⏹️ Arrêter", key="voice_recorder")
    processed_now = False
    if len(audio) > 0:
        wav = audio.set_frame_rate(16000).set_channels(1).export(format="wav").read()  # Whisper's native format
        digest = hashlib.sha256(wav).hexdigest()
        if digest != state.get("voice_last_audio"):  # the widget returns the same clip on every rerun
            state.voice_last_audio = digest
            _process(client, wav)
            processed_now = True
    if not processed_now and state.get("voice_tts"):
        st.audio(state.voice_tts, format="audio/mp3")  # replay the last answer; autoplay only for a fresh one

    previous = state.voice_exchanges[:-1] if processed_now else state.voice_exchanges
    if previous:
        st.divider()
        st.markdown("#### Derniers échanges")
        for exchange in previous[-HISTORY_SHOWN:]:
            st.markdown(f"**Vous :** {exchange['user']}")
            st.markdown(f"**Rihla :** {exchange['rihla']}")
    _sidebar()
