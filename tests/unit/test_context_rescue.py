"""Follow-up rescue: weak messages inherit the session's intent and destinations."""

import pytest

from app.agent.context import ConversationContext
from app.agent.orchestrator import AgentOrchestrator
from app.agent.prompts import ARABIC_WEATHER_INSTRUCTION, SYSTEM_PROMPT, build_user_prompt
from app.agent.tool_registry import ToolResult
from app.nlp.pipeline import NLPResult


def nlp(text: str, intent: str = "out_of_domain", ood: bool = True, destinations: list[str] | None = None) -> NLPResult:
    return NLPResult(
        original_text=text, normalized_text=text, language="fr", script="latin", language_confidence=0.9,
        is_tunisian=False, intent=intent, intent_confidence=0.4, is_out_of_domain=ood,
        ood_reason="intent_label" if ood else "in_domain", destinations=destinations or [],
    )


def context(turns: int = 2, intent: str | None = "weather", destinations: list[str] | None = None) -> ConversationContext:
    return ConversationContext("s", last_intent=intent, last_destinations=destinations or [], turn_count=turns)


rescue = AgentOrchestrator._rescue_with_context


@pytest.mark.parametrize("ood", [True, False])  # flagged out of domain, or only labelled so by a weak classifier
def test_temporal_followup_rescued(ood: bool) -> None:
    result = rescue(nlp("et demain ?", ood=ood), context(destinations=["djerba"]))
    assert (result.intent, result.is_out_of_domain, result.destinations) == ("weather", False, ["djerba"])


def test_comparative_followup_rescued() -> None:
    result = rescue(nlp("laquelle tu recommandes?"), context(destinations=["djerba", "sousse"]))
    assert (result.intent, result.is_out_of_domain, result.destinations) == ("destination", False, ["djerba", "sousse"])


def test_no_rescue_on_first_turn() -> None:
    weak = nlp("et demain ?")
    assert rescue(weak, context(turns=1, destinations=["djerba"])) is weak


def test_missing_destination_filled() -> None:
    result = rescue(nlp("météo ?", intent="weather", ood=False), context(destinations=["tunis"]))
    assert result.destinations == ["tunis"] and result.intent == "weather"


def test_temporal_followup_needs_a_weather_context() -> None:
    result = rescue(nlp("et demain ?"), context(intent="hotel_inquiry", destinations=["djerba"]))
    assert result.is_out_of_domain  # "demain" only inherits the weather intent


def test_unrelated_off_topic_message_is_not_rescued() -> None:
    result = rescue(nlp("recette de couscous pour mes jours de repos"), context(destinations=["djerba", "sousse"]))
    assert result.is_out_of_domain  # "pour"/"jours" must not match the word "ou"


def test_explicit_destination_is_kept() -> None:
    result = rescue(nlp("et demain à Tozeur ?", destinations=["tozeur"]), context(destinations=["djerba"]))
    assert result.destinations == ["tozeur"]


def test_pipeline_error_is_never_rescued() -> None:
    broken = NLPResult(
        original_text="et demain ?", normalized_text="et demain ?", language="unknown", script="mixed",
        language_confidence=0.0, is_tunisian=False, intent="out_of_domain", intent_confidence=0.0,
        is_out_of_domain=True, ood_reason="pipeline_error",
    )
    assert rescue(broken, context(destinations=["djerba"])) is broken


def test_last_intent_tracks_only_in_domain_turns() -> None:
    ctx = ConversationContext("s")
    ctx.update_from_nlp(nlp("météo Djerba", intent="weather", ood=False))
    ctx.update_from_nlp(nlp("et demain ?"))
    assert ctx.last_intent == "weather"
    ctx.update_from_nlp(nlp("un hôtel", intent="hotel_inquiry", ood=False))
    assert ctx.last_intent == "hotel_inquiry"


def test_prompts_forbid_weather_judgement() -> None:
    assert "Never add emotional or qualitative judgment" in SYSTEM_PROMPT
    tool = ToolResult(True, {"temperature_c": 22}, tool_name="get_weather")
    assert ARABIC_WEATHER_INSTRUCTION in build_user_prompt(nlp("x"), tool, [], "tun_ar")
    assert ARABIC_WEATHER_INSTRUCTION not in build_user_prompt(nlp("x"), tool, [], "fr")


# ---- end to end: real NLP + mock LLM + (rolled-back) dev database --------------------------------------------
from typing import Any  # noqa: E402

from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.agent.tool_registry import ToolRegistry  # noqa: E402
from app.integrations.llm.mock import MockLLMProvider  # noqa: E402
from app.nlp.intent_classifier import PROJECT_ROOT  # noqa: E402

_MODELS = PROJECT_ROOT / "data" / "models"
needs_models = pytest.mark.skipif(
    not (_MODELS / "intent_classifier.pkl").exists() or not (_MODELS / "lid.176.bin").exists(),
    reason="run scripts/download_models.py and scripts/train_intent.py first",
)


def _orchestrator() -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None)
    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=tools, llm=MockLLMProvider())


@needs_models
async def test_next_week_followup_answers_for_the_same_city(db_session: AsyncSession) -> None:
    orch = _orchestrator()
    await orch.process("météo Djerba cette semaine", "rescue-e2e-1", db_session)
    r = await orch.process("et pour la semaine prochaine ?", "rescue-e2e-1", db_session)
    assert (r.intent, r.destinations, r.tool_used, r.is_out_of_domain) == ("weather", ["djerba"], "get_weather", False)


@needs_models
async def test_recommendation_followup_compares_both_destinations(db_session: AsyncSession) -> None:
    orch = _orchestrator()
    for text in ("météo Djerba", "et Sousse ?"):
        await orch.process(text, "rescue-e2e-2", db_session)
    r = await orch.process("laquelle tu recommandes pour une famille ?", "rescue-e2e-2", db_session)
    assert r.tool_used == "get_destination_info" and r.tool_success and not r.is_out_of_domain
    assert r.destinations == ["sousse", "djerba"]


async def test_compare_tool_returns_both_destinations(db_session: AsyncSession) -> None:
    from app.nlp.entity_extractor import EntityResult

    result = await ToolRegistry().execute("destination", EntityResult(destinations=["sousse", "djerba"]), "c", db_session)
    assert result.success and [d["slug"] for d in result.data["compare"]] == ["sousse", "djerba"]
    assert all("description" not in d for d in result.data["compare"])
