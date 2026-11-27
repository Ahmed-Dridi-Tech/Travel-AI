"""A published agent version changes how its organization's chat behaves (instructions, tools, memory, knowledge); an organization
without one, and the demo organization with its seeded version, behave as before."""

import secrets
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import PLATFORM_RULES, SYSTEM_PROMPT
from app.core.config import get_settings
from app.integrations.llm.base import LLMMessage, LLMResponse
from app.integrations.llm.mock import MockLLMProvider
from app.services.agent_service import agent_service
from app.services.knowledge_service import KnowledgeService
from app.workers.document_processor import process_document
from tests.integration.test_tenant_isolation import World, chat, key_header, nlp_pipeline, world  # noqa: F401  (fixtures)
from tests.knowledge_helpers import FakeEmbedder, same_session

import uuid

HOURS = "Clinic opening hours: Monday to Friday 8 am to 6 pm, Saturday 9 am to 1 pm, closed on Sunday."
MEDICAL_PROMPT = "You are Dawa, the receptionist of the Al Shifa clinic. Be warm and brief."


class RecordingLLM(MockLLMProvider):
    def __init__(self) -> None:
        self.system_prompts: list[str | None] = []
        self.prompts: list[str] = []

    async def complete(self, messages: list[LLMMessage], system_prompt: str | None = None, *a: Any, **k: Any) -> LLMResponse:
        self.system_prompts.append(system_prompt)
        self.prompts.append(messages[-1].content)
        return await super().complete(messages, system_prompt, *a, **k)


@pytest.fixture
def llm(world: World) -> RecordingLLM:
    recorder = RecordingLLM()
    world.orchestrator.llm = recorder
    return recorder


async def publish(world: World, org_id: str, **config: Any):  # type: ignore[no-untyped-def]
    org = uuid.UUID(org_id)
    agent = await agent_service.create_agent(world.db, org, config.pop("name", "Dawa"), config.pop("industry", "medical"))
    do_publish = config.pop("publish", True)
    version = await agent_service.create_draft_version(
        world.db, agent.id, org, config.pop("instructions", MEDICAL_PROMPT), config.pop("greeting", "Bonjour, ici Dawa."), **config
    )
    if do_publish:
        await agent_service.publish_version(world.db, version.id, org)
    return agent, version


def session() -> str:
    return f"rt-{secrets.token_hex(6)}"


# ------------------------------------------------------------------ instructions and persona
async def test_an_organization_with_a_published_agent_uses_its_instructions(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id)
    r = await chat(world, key_header(world.key_a), session())
    assert r.status_code == 200
    body = r.json()
    assert (body["agent_name"], body["industry"], body["agent_version"]) == ("Dawa", "travel", 1)  # its own agent, not a demo persona
    (system,) = llm.system_prompts
    assert system.startswith(MEDICAL_PROMPT) and SYSTEM_PROMPT not in system
    assert PLATFORM_RULES in system  # its prompt cannot drop the "facts only from the data" rules


async def test_instructions_that_already_carry_the_rules_are_not_given_them_twice(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id, instructions=SYSTEM_PROMPT)
    await chat(world, key_header(world.key_a), session())
    assert llm.system_prompts == [SYSTEM_PROMPT]  # the seeded demo agent: byte for byte what it always was


async def test_an_organization_without_an_agent_gets_the_built_in_behaviour(world: World, llm: RecordingLLM) -> None:
    r = await chat(world, key_header(world.key_b), session())
    assert r.status_code == 200 and (r.json()["agent_name"], r.json()["agent_version"]) == ("Rihla", None)
    assert llm.system_prompts == [SYSTEM_PROMPT]


async def test_a_draft_is_not_live_until_it_is_published(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id, publish=False)
    r = await chat(world, key_header(world.key_a), session())
    assert r.json()["agent_version"] is None and llm.system_prompts == [SYSTEM_PROMPT]


async def test_the_demo_organization_runs_its_seeded_version(world: World, llm: RecordingLLM) -> None:
    r = await chat(world, {}, session())
    assert (r.json()["agent_name"], r.json()["agent_version"]) == ("Rihla", 1) and llm.system_prompts == [SYSTEM_PROMPT]


async def test_the_environment_persona_never_renames_another_organizations_agent(world: World, llm: RecordingLLM, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_INDUSTRY", "realestate")
    get_settings.cache_clear()
    await publish(world, world.a.org_id, name="Nour", industry="medical")
    assert (await chat(world, key_header(world.key_a), session())).json()["agent_name"] == "Nour"  # its own agent
    assert (await chat(world, key_header(world.key_b), session())).json()["agent_name"] == "Aqar"  # no agent: the deployment fallback
    assert (await chat(world, key_header(world.key_a), session(), industry="medical")).json()["agent_name"] == "Dawa"  # ?industry= asks for a persona by name


async def test_each_organization_gets_its_own_agent(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id, name="Dawa", instructions="You are Dawa. " + MEDICAL_PROMPT)
    await publish(world, world.b.org_id, name="Aqar", industry="realestate", instructions="You are Aqar, a real-estate assistant. Be concise.")
    a = (await chat(world, key_header(world.key_a), session())).json()
    b = (await chat(world, key_header(world.key_b), session())).json()
    assert (a["agent_name"], b["agent_name"]) == ("Dawa", "Aqar")
    assert "Dawa" in llm.system_prompts[0] and "Aqar" not in llm.system_prompts[0] and "Aqar" in llm.system_prompts[1]


# ------------------------------------------------------------------ tools
async def test_a_disabled_tool_is_not_run(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id, tool_config={"enabled_tools": ["faq"]})
    r = await chat(world, key_header(world.key_a), session(), "météo Djerba")
    assert r.json()["tool_used"] == "get_weather" and r.json()["tool_success"] is False
    assert "tool_disabled:weather" in llm.prompts[0]  # the model is told the tool is off, so it says it cannot help with that
    enabled = await chat(world, key_header(world.key_b), session(), "météo Djerba")  # no agent: every tool
    assert enabled.json()["tool_success"] is True


async def test_an_agent_without_a_tool_list_has_every_tool(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id, tool_config={})
    assert (await chat(world, key_header(world.key_a), session(), "météo Djerba")).json()["tool_success"] is True


# ------------------------------------------------------------------ memory
async def test_memory_turns_limit_the_history_sent_to_the_model(world: World, llm: RecordingLLM) -> None:
    await publish(world, world.a.org_id, memory_config={"turns": 0})
    sid = session()
    await chat(world, key_header(world.key_a), sid, "météo Djerba")
    await chat(world, key_header(world.key_a), sid, "et Tozeur ?")
    assert "Recent conversation:" not in llm.prompts[-1]
    await chat(world, key_header(world.key_b), sid, "météo Djerba")
    await chat(world, key_header(world.key_b), sid, "météo Tozeur")
    assert "Recent conversation:" in llm.prompts[-1]  # the default memory keeps the turns


# ------------------------------------------------------------------ knowledge
async def with_knowledge(world: World, tmp_path: Path, org_id: str, document: str = HOURS) -> uuid.UUID:
    org = uuid.UUID(org_id)
    service = KnowledgeService(root=tmp_path, embedder=FakeEmbedder())
    world.orchestrator.knowledge = service
    kb = await service.create_knowledge_base(world.db, org, "Clinic FAQ")
    doc = await service.upload_document(world.db, kb.id, org, "hours.txt", document.encode(), "txt")
    await world.db.commit()
    await process_document(doc.id, org, session_factory=same_session(world.db), root=tmp_path, embedder=service.embedder)
    return kb.id


async def test_the_agent_answers_from_its_knowledge_base(world: World, llm: RecordingLLM, tmp_path: Path) -> None:
    kb = await with_knowledge(world, tmp_path, world.a.org_id)
    await publish(world, world.a.org_id, knowledge_base_ids=[kb])
    r = await chat(world, key_header(world.key_a), session(), "What are the clinic opening hours on Saturday?")
    assert r.status_code == 200 and len(llm.prompts) == 1, r.json()  # the model was asked (not the canned "out of scope" answer)
    assert "KNOWLEDGE:" in llm.prompts[0] and "Saturday 9 am to 1 pm" in llm.prompts[0]  # whatever tool the classifier picked, the passage reaches the prompt


class ForceOutOfDomain:
    """The trained classifier knows travel only; a clinic question is "out of domain" to it. This makes that deterministic."""

    def __init__(self, real: Any) -> None:
        self.real = real

    def analyze(self, text: str) -> Any:
        from dataclasses import replace

        return replace(self.real.analyze(text), intent="out_of_domain", is_out_of_domain=True, ood_reason="intent_label")


async def test_a_question_outside_the_travel_domain_is_answered_from_the_documents(world: World, llm: RecordingLLM, tmp_path: Path) -> None:
    kb = await with_knowledge(world, tmp_path, world.a.org_id)
    await publish(world, world.a.org_id, knowledge_base_ids=[kb])
    world.orchestrator.nlp = ForceOutOfDomain(world.orchestrator.nlp)
    r = await chat(world, key_header(world.key_a), session(), "Is the clinic closed on Sunday?")
    assert r.json()["tool_used"] == "knowledge" and r.json()["is_out_of_domain"] is True and len(llm.prompts) == 1
    assert "closed on Sunday" in llm.prompts[0]  # the passage answers; the canned "I only do travel" reply is bypassed
    other = await chat(world, key_header(world.key_b), session(), "Is the clinic closed on Sunday?")  # no agent, no knowledge: canned
    assert other.json()["tool_used"] == "none" and len(llm.prompts) == 1


async def test_an_unrelated_question_still_gets_the_out_of_scope_answer(world: World, llm: RecordingLLM, tmp_path: Path) -> None:
    kb = await with_knowledge(world, tmp_path, world.a.org_id)
    await publish(world, world.a.org_id, knowledge_base_ids=[kb])
    r = await chat(world, key_header(world.key_a), session(), "recette de couscous")
    assert r.json()["is_out_of_domain"] is True and llm.prompts == []  # nothing relevant in the documents: canned, no model call


async def test_without_a_knowledge_base_nothing_is_searched(world: World, llm: RecordingLLM, tmp_path: Path) -> None:
    await with_knowledge(world, tmp_path, world.a.org_id)  # a knowledge base exists, but the agent does not use it
    await publish(world, world.a.org_id)
    await chat(world, key_header(world.key_a), session(), "What are the clinic opening hours on Saturday?")
    assert all("KNOWLEDGE:" not in p for p in llm.prompts)


async def test_a_knowledge_failure_does_not_break_the_chat(world: World, llm: RecordingLLM, tmp_path: Path) -> None:
    kb = await with_knowledge(world, tmp_path, world.a.org_id)
    await publish(world, world.a.org_id, knowledge_base_ids=[kb])

    class Broken:
        async def search_knowledge(self, *a: Any, **k: Any) -> list[Any]:
            raise RuntimeError("index unavailable")

        is_relevant = staticmethod(lambda hit: True)

    world.orchestrator.knowledge = Broken()
    r = await chat(world, key_header(world.key_a), session(), "météo Djerba")
    assert r.status_code == 200 and r.json()["tool_success"] is True
