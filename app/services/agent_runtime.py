"""Which agent answers a request: the organization's published agent version, or the built-in defaults.

One place decides it for the text chat (chat_service) and the voice worker, so both behave the same.

Rules
- An organization with a published agent runs that version: its instructions, tools, memory, languages and knowledge.
- An organization without one gets the built-in behaviour, with the persona from the request's `industry` or, failing that, the
  AGENT_INDUSTRY setting (the original demo switch, still a fallback).
- A demo-style persona (Dawa, Aqar) is applied on top of a version only when the request asks for one by name (?industry=...), or,
  for the demo organization alone, when AGENT_INDUSTRY says so: a deployment setting must not rename another organization's agent."""

import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import resolve_industry
from app.core.constants import DEMO_ORG_ID
from app.database.models import AgentVersion
from app.services.agent_service import agent_service


@dataclass(frozen=True)
class ResolvedAgent:
    version: AgentVersion | None  # None = built-in defaults
    industry: str  # the persona key handed to the orchestrator ("travel" = no persona prefix)
    agent_name: str
    greeting: str | None

    @property
    def version_number(self) -> int | None:
        return self.version.version_number if self.version else None


async def resolve_agent(db: AsyncSession, org_id: uuid.UUID, requested_industry: str | None = None) -> ResolvedAgent:
    version = await agent_service.get_org_active_agent(db, org_id)
    if version is None:
        profile = resolve_industry(requested_industry)  # exactly the pre-agents behaviour
        return ResolvedAgent(None, profile.key, profile.agent_name, profile.greeting)

    named = requested_industry is not None or org_id == DEMO_ORG_ID
    persona = resolve_industry(requested_industry) if named else None
    if persona is not None and persona.key != "travel":
        return ResolvedAgent(version, persona.key, persona.agent_name, persona.greeting)
    return ResolvedAgent(version, "travel", version.agent.name, version.greeting)
