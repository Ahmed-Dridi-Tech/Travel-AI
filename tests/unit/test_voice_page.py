"""Voice page: spoken-text preparation and a headless render (the recorder widget itself needs a browser)."""

import sys

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from app.nlp.intent_classifier import PROJECT_ROOT  # noqa: E402

FRONTEND = PROJECT_ROOT / "frontend"


@pytest.fixture(autouse=True)
def _frontend_on_path() -> None:
    if str(FRONTEND) not in sys.path:
        sys.path.insert(0, str(FRONTEND))


def test_speech_text_strips_markdown_and_respects_the_tts_limit() -> None:
    from views.voice_chat import MAX_SPOKEN_CHARS, speech_text

    assert speech_text("**Mardi** : 23 °C\n- *peu* nuageux") == "Mardi : 23 °C peu nuageux"
    long = "Une phrase assez longue pour le test. " * 40
    spoken = speech_text(long)
    assert len(spoken) <= MAX_SPOKEN_CHARS and spoken.endswith(".")
    assert len(speech_text("x" * 900)) <= MAX_SPOKEN_CHARS  # no sentence end and no space: hard cut


def test_voice_page_is_in_the_navigation_and_renders() -> None:
    at = AppTest.from_file(str(FRONTEND / "streamlit_app.py"), default_timeout=30).run()
    assert "🎤 Mode Vocal" in at.radio[0].options
    assert at.radio[0].options.index("🎤 Mode Vocal") == 1
    at.radio[0].set_value("🎤 Mode Vocal").run()
    assert not at.exception
    assert at.title[0].value == "🎤 Rihla — Mode Vocal"
    assert any("Nouvelle conversation" in b.label for b in at.sidebar.button)
