"""Text-to-speech with gTTS (Google Translate TTS: free, no API key, needs internet)."""

import io
from functools import lru_cache


class TTSError(Exception):
    """Speech synthesis failed (gTTS missing, no internet, unsupported text)."""


class GTTSService:
    """Turns a reply into MP3 bytes in the language the customer used."""

    LANGUAGE_TO_GTTS = {
        "fr": "fr",
        "en": "en",
        "ar": "ar",
        "tun_ar": "ar",  # gTTS has no Tunisian dialect: use Arabic
        "tun_lat": "fr",  # Tunisian Latin gets a French reply, so French voice
        "unknown": "fr",
    }

    def synthesize(self, text: str, language: str) -> bytes:
        """Return MP3 bytes. Unknown languages fall back to French. Blocking (network call)."""
        try:
            from gtts import gTTS
        except ImportError as exc:
            raise TTSError("gTTS is not installed") from exc
        gtts_lang = self.LANGUAGE_TO_GTTS.get(language, "fr")
        buffer = io.BytesIO()
        try:
            gTTS(text=text, lang=gtts_lang, slow=False).write_to_fp(buffer)
        except Exception as exc:  # noqa: BLE001 - gTTS raises assorted network/parse errors
            raise TTSError(f"speech synthesis failed ({type(exc).__name__})") from exc
        return buffer.getvalue()

    def synthesize_to_file(self, text: str, language: str, path: str) -> None:
        """Write the MP3 to `path`."""
        with open(path, "wb") as handle:
            handle.write(self.synthesize(text, language))


@lru_cache(maxsize=1)
def get_tts_service() -> GTTSService:
    """Shared service (stateless)."""
    return GTTSService()
