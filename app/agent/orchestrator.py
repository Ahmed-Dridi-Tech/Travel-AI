"""Agent orchestrator: NLP -> persistence -> tool -> LLM formatting -> persistence."""

import logging
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.context import ContextStore, ConversationContext
from app.agent.contact import ContactInfo, PendingContact, absorb, question_for
from app.agent.hotels import (
    HotelRequest, apply_to_entities, choose_offer, YEAR_ONLY, correct_year, first_city, has_stay_details, place_from_hotel_request, request_from_entities,
)
from app.agent.prompts import (
    FALLBACK_MESSAGES,
    OOD_MESSAGES,
    PAUSED_MESSAGES,
    REFERENCE_LINES,
    build_user_prompt,
    system_prompt_for,
    message_group,
)
from app.agent.tool_registry import HEALTHCARE_TOOLS, ToolRegistry, ToolResult, get_enabled_tools
from app.core.config import get_settings
from app.core.constants import DEMO_ORG_ID
from app.database.models import AgentVersion, RoleEnum
from app.database.repositories import conversation_repo, message_repo
from app.integrations.llm.base import BaseLLMProvider, LLMMessage
from app.industry_packs.healthcare.routing import route_intent as route_healthcare_intent
from app.integrations.llm.provider import get_llm_provider
from app.nlp.language_detector import MIN_RELIABLE_CONFIDENCE
from app.nlp import get_pipeline
from app.nlp.pipeline import OOD_LABEL, NLPResult
from app.services.billing_service import BillingService
from app.services.usage_service import UsageService

logger = logging.getLogger(__name__)

HISTORY_MESSAGES = 5
KNOWLEDGE_PASSAGES = 3  # passages from the agent's knowledge bases that reach the prompt
HOTEL_LIST_MAX_TOKENS = 1100  # four or five hotels with prices and amenities do not fit in the usual 500 and would be cut mid-sentence
MISREAD_CONFIDENCE = 0.5  # below this, an intent is a guess: an open hotel request is a better reading of a message with dates or guests
IMPLICIT_DESTINATION_INTENTS = {"weather", "destination", "hotel_inquiry", "flight_inquiry"}

_TEMPORAL_FOLLOWUP = re.compile(
    r"\b(semaine prochaine|next week|demain|tomorrow|weekend|week-end|ce soir|tonight|après-demain|apres-demain"
    r"|la semaine d'après|le lendemain)\b"
)
_COMPARATIVE_FOLLOWUP = re.compile(
    r"\b(laquelle|lequel|tu recommandes|you recommend|meilleur\w*|better|best|prefer|préfères|vs|ou"
    r"|comparer|compare|différence|difference)\b"
)


@dataclass
class AgentResponse:
    """Everything the API layer needs to answer one chat turn."""

    response_text: str
    language: str
    intent: str
    is_out_of_domain: bool
    destinations: list[str]
    tool_used: str
    tool_success: bool
    is_tunisian: bool
    processing_time_ms: float
    llm_tokens_used: int
    message_id: str = ""
    inquiry_status: str | None = None
    extras: dict[str, str] = field(default_factory=dict)


class AgentOrchestrator:
    """Runs one conversational turn. The LLM only formats what NLP and tools produced."""

    def __init__(
        self,
        nlp: Any | None = None,
        tool_registry: ToolRegistry | None = None,
        llm: BaseLLMProvider | None = None,
        contexts: ContextStore | None = None,
        require_contact: bool | None = None,
        agent_version: AgentVersion | None = None,
        knowledge: Any | None = None,
    ) -> None:
        self.nlp = nlp or get_pipeline()
        self.tool_registry = tool_registry or ToolRegistry()
        self.llm = llm or get_llm_provider()
        self.contexts = contexts or ContextStore()
        self.require_contact = get_settings().require_contact_details if require_contact is None else require_contact
        self.agent_version = agent_version  # the configuration used when a call brings none (None: the built-in defaults)
        self.knowledge = knowledge  # anything with search_knowledge/is_relevant; None = the shared knowledge service

    async def process(
        self, user_message: str, session_id: str, db: AsyncSession, industry: str | None = None, org_id: uuid.UUID = DEMO_ORG_ID,
        agent_version: AgentVersion | None = None,
    ) -> AgentResponse:
        """Handle one user message end to end. LLM or tool failures never propagate.
        `industry`: demo persona for this request (see prompts.INDUSTRIES); None = the AGENT_INDUSTRY setting.
        `org_id`: the organization the conversation belongs to; its conversations, inquiries and session context are
        looked up and created under it only.
        `agent_version`: the published configuration to run (instructions, tools, memory, languages, knowledge bases); None = the
        constructor's, and without one the built-in defaults, exactly as before agents were configurable."""
        started = time.perf_counter()
        if await self._ai_paused(db, org_id, session_id):  # a person has this conversation: before any NLP, tool or LLM work
            return await self._reply_while_paused(user_message, session_id, db, org_id, started)
        settings = get_settings()
        config = agent_version or self.agent_version
        memory = (config.memory_config or {}) if config else {}
        history_turns = memory.get("turns", HISTORY_MESSAGES)
        use_rescue = memory.get("rescue", True)
        tool_config = getattr(config, "effective_tool_config", None) if config else None
        if config and tool_config is None:
            tool_config = config.tool_config
        enabled_tools = frozenset(get_enabled_tools(tool_config)) if config else None
        language_config = (getattr(config, "effective_language_config", None) or config.language_config) if config else None
        default_language = ((language_config or {}).get("primary") if config else None) or "fr"
        instructions = (getattr(config, "effective_instructions", None) or config.instructions) if config else None
        # the healthcare pack: only an agent that EXPLICITLY enables a healthcare tool reads messages for them (an agent with no tool list
        # has every tool, and must not start answering "horaires" or "douleur" as a clinic)
        healthcare_on = bool(tool_config and tool_config.get("enabled_tools") and enabled_tools and HEALTHCARE_TOOLS & enabled_tools)
        nlp: NLPResult = await run_in_threadpool(self.nlp.analyze, user_message)

        ctx = self.contexts.get(session_id, org_id)
        ctx.update_from_nlp(nlp)
        contact_turn = False
        if self.require_contact:  # name / phone / callback time: read explicit statements always, bare answers when asked
            pending = ctx.pending_contact
            current = ctx.contact  # what the customer has given so far (the session's `phone` already holds this message's number)
            updated, gave = absorb(current, nlp, current.missing()[0] if pending and current.missing() else None)
            ctx.contact = updated
            if updated.phone:
                ctx.phone = updated.phone
            if pending is not None and gave:
                contact_turn = True
                nlp = replace(nlp, intent=pending.intent, is_out_of_domain=False, ood_reason="contact_answer")
        if not contact_turn:
            nlp = self._rescue_with_context(nlp, ctx) if use_rescue else nlp  # "et demain ?" / "et Sousse ?" reuse the session's intent and places
        chosen = None if contact_turn else choose_offer(nlp.original_text, ctx.pending_hotel_offers())  # "la deuxième": a hotel just shown
        if chosen:
            nlp = replace(nlp, intent="hotel_inquiry", is_out_of_domain=False, ood_reason="hotel_choice")
        elif not contact_turn:
            nlp = self._rescue_hotel_details(nlp, ctx) if use_rescue else nlp  # "du 20 au 27 décembre" / "2 personnes" answering a hotel question
        if healthcare_on and not contact_turn and not chosen:
            routed = route_healthcare_intent(nlp.original_text)  # keywords only, never the model: a symptom is triaged whatever the classifier thinks
            if routed:
                nlp = replace(nlp, intent=routed, is_out_of_domain=False, ood_reason="healthcare_keyword")
        entities = nlp.entities
        if entities.phone is None and ctx.phone:
            entities = replace(entities, phone=ctx.phone)  # given in an earlier message of this session
        if contact_turn and ctx.pending_contact is not None:
            entities = replace(ctx.pending_contact.entities, phone=entities.phone or ctx.pending_contact.entities.phone)  # the request being completed
        elif not chosen and nlp.intent == "hotel_inquiry" and not nlp.is_out_of_domain:
            earlier = ctx.hotel_request or HotelRequest()
            stay = request_from_entities(entities)
            if not stay.city and not earlier.city:
                # a city the NLP does not know ("hôtels à Jean-Dobain"): searched as typed, never dropped
                stay = replace(stay, city=place_from_hotel_request(nlp.original_text))
            request = earlier.merged_with(stay)
            if not request.city:  # lost between turns: the last place the customer named
                request = replace(request, city=first_city(ctx.last_destinations))
            if not entities.dates and not entities.travelers:
                request = correct_year(request, nlp.original_text)  # "c'est 2026, pas 2016"
            ctx.hotel_request = request  # the stay is completed turn by turn
            entities = apply_to_entities(request, entities)

        # Conversation + history (loaded before saving, so the current turn is not duplicated).
        history: list[LLMMessage] = []
        conversation = await conversation_repo.get_by_session_id(db, session_id, org_id=org_id)
        language = self._resolve_language(nlp, ctx.language, ctx.turn_count, conversation, default_language)
        group = message_group(language)
        if conversation is None:
            conversation = await conversation_repo.create_with_first_message(db, session_id, language, user_message, org_id=org_id)
            await message_repo.update(db, conversation.messages[0], intent=nlp.intent, confidence=nlp.intent_confidence)
        else:
            recent = await message_repo.get_by_conversation(db, conversation.id, limit=history_turns) if history_turns > 0 else []
            history = [LLMMessage(m.role.value, m.content) for m in recent]
            if language != "unknown" and conversation.language != language:
                await conversation_repo.update(db, conversation, language=language)
            await message_repo.add_message(
                db, conversation.id, RoleEnum.USER, user_message, nlp.intent, nlp.intent_confidence
            )
        ctx.conversation_id = str(conversation.id)

        tool_result = ToolResult(success=True, tool_name="none")
        tokens = 0
        usage: dict[str, Any] = {}  # what the language model used this turn (input / output tokens, model), for the metering
        passages = [] if contact_turn else await self._knowledge_for(config, user_message, org_id, db, nlp)
        knowledge_only = nlp.is_out_of_domain and nlp.ood_reason != "pipeline_error" and bool(passages)  # outside the trained domain, but the agent's documents answer
        if nlp.ood_reason == "pipeline_error":
            reply = FALLBACK_MESSAGES[group]
        elif nlp.is_out_of_domain and not knowledge_only:
            reply = OOD_MESSAGES[group]  # canned: no LLM cost, no prompt-injection surface
        else:
            contact = self._contact_for(ctx, entities) if self.require_contact else None
            if knowledge_only:
                tool_result = ToolResult(success=True, tool_name="knowledge")
            elif contact_turn and ctx.pending_contact is not None:
                tool_result = await self._resume_pending(ctx.pending_contact, entities, contact, str(conversation.id), db, language, org_id, enabled_tools)  # type: ignore[arg-type]
            elif chosen:
                tool_result = await self.tool_registry.confirm_hotel_choice(
                    chosen, entities, str(conversation.id), db, user_message, language, contact, org_id=org_id, enabled_tools=enabled_tools
                )
                if tool_result.success:
                    ctx.finish_hotel_booking()
                else:
                    ctx.hotel_offers = []  # expired or failed: the customer has to see fresh offers
            else:
                tool_result = await self.tool_registry.execute(
                    nlp.intent, entities, str(conversation.id), db, message=user_message, language=language, contact=contact, org_id=org_id,
                    enabled_tools=enabled_tools,
                )
                if tool_result.state.get("hotel_offers"):
                    ctx.show_hotel_offers(tool_result.state["hotel_offers"])
                elif nlp.intent == "hotel_inquiry":
                    ctx.hotel_offers = []  # a new hotel request without offers: the old list is no longer what is on screen
            waiting = tool_result.state.get("pending_contact")
            if waiting:  # complete, except for the details needed to call the customer back: keep it until they are given
                ctx.pending_contact = PendingContact(
                    kind=waiting["kind"], intent=nlp.intent, entities=entities, message=user_message,
                    chosen=waiting.get("chosen"), extras=waiting.get("extras", {}),
                )
            elif not knowledge_only and tool_result.data.get("status") != "need_contact" and (contact_turn or nlp.intent in ("flight_inquiry", "hotel_inquiry", "appointment")):
                ctx.pending_contact = None  # recorded, replaced by a new request, or abandoned (an offer that expired, a failure); a weather question in between changes nothing
            reference = tool_result.data.get("reference") if tool_result.success else None
            if reference:
                ctx.last_reference = reference
                ctx.hotel_request = None  # recorded: the next hotel request starts from scratch
            if tool_result.data.get("status") == "need_contact":
                reply, tokens = question_for(tool_result.data["missing_field"], group), 0  # one canned question, no LLM
            elif tool_result.data.get("direct_reply"):
                reply, tokens = tool_result.data["direct_reply"], 0  # a fixed text (triage, emergency numbers, clinic, appointment): never the model
            else:
                reply, tokens = await self._format_reply(
                    nlp, tool_result, history, language, group, settings, ctx.last_reference, industry,
                    instructions, passages, usage,
                )
            if reference and reference not in reply:  # the customer must always get the number, whatever the LLM wrote
                reply = f"{reply.rstrip()}\n\n{REFERENCE_LINES[group].format(reference=reference)}"

        assistant = await message_repo.add_message(
            db, conversation.id, RoleEnum.ASSISTANT, reply, nlp.intent, nlp.intent_confidence
        )
        await self._mirror_to_inbox(db, conversation.id)
        await self._meter(db, org_id, conversation.id, config, usage, nlp.intent, tool_result.tool_name)
        return AgentResponse(
            response_text=reply,
            language=language,
            intent=nlp.intent,
            is_out_of_domain=nlp.is_out_of_domain,
            destinations=entities.destinations,
            tool_used=tool_result.tool_name,
            tool_success=tool_result.success,
            is_tunisian=nlp.is_tunisian,
            processing_time_ms=(time.perf_counter() - started) * 1000,
            llm_tokens_used=tokens,
            message_id=str(assistant.id),
            inquiry_status=tool_result.data.get("inquiry_status"),
        )

    async def _knowledge_for(self, config: AgentVersion | None, message: str, org_id: uuid.UUID, db: AsyncSession, nlp: NLPResult) -> list[str]:
        """The passages of the agent's knowledge bases that answer `message` (best first, at most KNOWLEDGE_PASSAGES), or []. A knowledge
        failure never costs the customer an answer."""
        if config is None or not config.knowledge_base_ids or nlp.intent == "smalltalk" or nlp.ood_reason == "pipeline_error":
            return []
        service = self.knowledge
        if service is None:
            from app.services.knowledge_service import knowledge_service as service  # noqa: PLC0415 - imported when first needed

        try:
            kb_ids = [uuid.UUID(str(i)) for i in config.knowledge_base_ids]
            hits = await service.search_knowledge(db, kb_ids, org_id, message, top_k=KNOWLEDGE_PASSAGES)
            return [hit.content for hit in hits if service.is_relevant(hit)]
        except Exception:  # noqa: BLE001
            logger.exception("Knowledge search failed; answering without it")
            return []

    @staticmethod
    async def _ai_paused(db: AsyncSession, org_id: uuid.UUID, session_id: str) -> bool:
        """Has a person taken over this session's conversation? Fails open (the assistant answers) if the lookup itself fails."""
        if not hasattr(db, "begin_nested"):  # a test double instead of a session
            return False
        try:
            from app.services import conversation_service

            return await conversation_service.is_ai_paused(db, org_id, session_id)
        except Exception:  # noqa: BLE001
            logger.exception("Could not check whether the assistant is paused")
            return False

    async def _reply_while_paused(self, user_message: str, session_id: str, db: AsyncSession, org_id: uuid.UUID, started: float) -> AgentResponse:
        """The fixed answer of a conversation a person has taken over. The customer's message is still stored (and mirrored into the inbox,
        where the agent reads it); nothing else runs: no NLP, no tool, no LLM."""
        conversation = await conversation_repo.get_by_session_id(db, session_id, org_id=org_id)
        language = conversation.language if conversation is not None and conversation.language != "unknown" else "fr"
        reply = PAUSED_MESSAGES[message_group(language)]
        if conversation is None:  # cannot normally happen (a paused conversation mirrors an existing chat)
            conversation = await conversation_repo.create_with_first_message(db, session_id, language, user_message, org_id=org_id)
        else:
            await message_repo.add_message(db, conversation.id, RoleEnum.USER, user_message, "human_takeover", None)
        assistant = await message_repo.add_message(db, conversation.id, RoleEnum.ASSISTANT, reply, "human_takeover", None)
        await self._mirror_to_inbox(db, conversation.id)
        await self._meter(db, org_id, conversation.id, None, {}, "human_takeover", "none")  # still an API call; no model was used
        return AgentResponse(
            response_text=reply, language=language, intent="human_takeover", is_out_of_domain=False, destinations=[], tool_used="none",
            tool_success=True, is_tunisian=language in ("tun_ar", "tun_lat"), processing_time_ms=(time.perf_counter() - started) * 1000,
            llm_tokens_used=0, message_id=str(assistant.id),
        )

    @staticmethod
    async def _meter(db: AsyncSession, org_id: uuid.UUID, conversation_id: Any, config: AgentVersion | None, usage: dict[str, Any], intent: str, tool: str) -> None:
        """Counts this turn for the organization: the model's input and output tokens, and one API call. Never raises (UsageService.record
        swallows its own failures) and never blocks the answer; going over the plan only logs a warning in this phase."""
        if not hasattr(db, "begin_nested"):  # a test double instead of a session
            return
        version_id = getattr(config, "id", None)
        detail = {"intent": intent, "tool": tool}
        for kind, key in (("llm_tokens_input", "input"), ("llm_tokens_output", "output")):
            await UsageService.record(
                db, org_id, kind, int(usage.get(key) or 0), model=usage.get("model"), conversation_id=conversation_id, agent_version_id=version_id, metadata=detail,
            )
        await UsageService.record(db, org_id, "api_call", 1, conversation_id=conversation_id, agent_version_id=version_id, metadata=detail)
        await BillingService.warn_if_over_limit(db, org_id, "api_call")

    @staticmethod
    async def _mirror_to_inbox(db: AsyncSession, chat_conversation_id: Any) -> None:
        """If this chat has an inbox conversation (an inquiry was recorded in it), the new turn goes into that thread too, so the agent
        who opens it sees the whole exchange. Never costs the customer's answer: a savepoint, and a failure is only logged."""
        if not hasattr(db, "begin_nested"):
            return
        try:
            from app.services import conversation_service

            async with db.begin_nested():
                await conversation_service.mirror_chat(db, chat_conversation_id)
        except Exception:  # noqa: BLE001
            logger.exception("Could not mirror the chat turn into the inbox")

    @staticmethod
    def _contact_for(ctx: ConversationContext, entities: Any) -> ContactInfo:
        """Name and callback time from the session, the phone from this message or earlier ones."""
        return ContactInfo(ctx.contact.name, ctx.contact.phone or entities.phone or ctx.phone, ctx.contact.callback_time)

    async def _resume_pending(
        self, pending: PendingContact, entities: Any, contact: ContactInfo | None, conversation_id: str, db: AsyncSession, language: str,
        org_id: uuid.UUID = DEMO_ORG_ID, enabled_tools: frozenset[str] | None = None,
    ) -> ToolResult:
        """The customer answered a contact question: ask the next one, or record the request now that it is complete."""
        tool_name = {"flight_inquiry": "submit_flight_inquiry", "appointment": "book_appointment"}.get(pending.intent, "submit_hotel_inquiry")
        if contact is not None and contact.missing():
            kind = {"flight_inquiry": "flight", "appointment": "appointment"}.get(pending.intent, "hotel")
            missing = contact.missing()
            return ToolResult(True, {"inquiry_type": kind, "status": "need_contact", "missing_field": missing[0], "missing_fields": missing}, tool_name=tool_name)
        if pending.kind == "hotel_choice" and pending.chosen is not None:
            return await self.tool_registry.confirm_hotel_choice(pending.chosen, entities, conversation_id, db, pending.message, language, contact, org_id=org_id, enabled_tools=enabled_tools)
        return await self.tool_registry.execute(
            pending.intent, entities, conversation_id, db, message=pending.message, language=language, contact=contact, resume=pending.extras,
            org_id=org_id, enabled_tools=enabled_tools,
        )

    @staticmethod
    def _rescue_with_context(nlp: NLPResult, ctx: ConversationContext) -> NLPResult:
        """Enrich a weak follow-up from the session context. `ctx.turn_count` already counts this turn,
        so context exists from the second message on. Returns a new NLPResult (the NLP result is frozen)."""
        if ctx.turn_count <= 1 or nlp.ood_reason == "pipeline_error":
            return nlp
        if nlp.is_out_of_domain or nlp.intent == OOD_LABEL:
            text = nlp.normalized_text.lower()
            if ctx.last_intent == "weather" and _TEMPORAL_FOLLOWUP.search(text):
                return replace(
                    nlp, intent="weather", is_out_of_domain=False, ood_reason="context_rescue",
                    destinations=nlp.destinations or ctx.last_destinations[:1],
                )
            if ctx.last_destinations and _COMPARATIVE_FOLLOWUP.search(text):
                return replace(
                    nlp, intent="destination", is_out_of_domain=False, ood_reason="context_rescue",
                    destinations=nlp.destinations or ctx.last_destinations[:2],
                )
            return nlp
        if nlp.intent in IMPLICIT_DESTINATION_INTENTS and not nlp.destinations and ctx.last_destinations:
            return replace(nlp, destinations=ctx.last_destinations[:1])
        return nlp

    @staticmethod
    def _rescue_hotel_details(nlp: NLPResult, ctx: ConversationContext) -> NLPResult:
        """While a hotel request is open, a weak message that carries dates or a guest count answers it
        ("du 20 au 27 décembre", "2 personnes", "on est 4"): treat it as part of the hotel request."""
        weak = nlp.is_out_of_domain or nlp.intent in (OOD_LABEL, "smalltalk")
        if ctx.hotel_request is None or nlp.ood_reason == "pipeline_error":
            return nlp
        year_fix = (  # "l'année c'est 2026": a bare year correcting the stay already given
            ctx.hotel_request.check_in is not None and not nlp.entities.dates and not nlp.destinations
            and bool(YEAR_ONLY.search(nlp.original_text)) and (weak or nlp.intent == "destination")
        )
        # "from 1 to 10 december, 2 people" can be read as a destination question or an FAQ: with a hotel request open and
        # a real stay detail in it (a check-in or a guest count; a bare month is not one) it answers the request
        stay_detail = request_from_entities(nlp.entities)
        has_detail = stay_detail.check_in is not None or stay_detail.guests is not None
        uncertain = nlp.intent_confidence < MISREAD_CONFIDENCE and not nlp.destinations and nlp.intent not in ("hotel_inquiry", "flight_inquiry")
        misread = has_detail and (nlp.intent in ("destination", "travel_faq") or uncertain)  # "from 1 to 10 December" read as a currency question
        if not year_fix and not misread and (not weak or not has_stay_details(nlp.entities)):
            return nlp
        return replace(nlp, intent="hotel_inquiry", is_out_of_domain=False, ood_reason="context_rescue")

    @staticmethod
    def _resolve_language(nlp: NLPResult, ctx_language: str | None, turn_count: int, conversation, default: str = "fr") -> str:  # type: ignore[no-untyped-def]
        """Never return 'unknown'. A reliable detection wins; otherwise reuse the session's language
        (context, else the stored conversation) from the second message on; the first message keeps
        the detector's script-based guess ('fr' for Latin text)."""
        if nlp.language != "unknown" and nlp.language_confidence >= MIN_RELIABLE_CONFIDENCE:
            return nlp.language
        stored = conversation.language if conversation is not None and conversation.language != "unknown" else None
        if turn_count > 1 or stored:
            return ctx_language or stored or default
        return nlp.language if nlp.language != "unknown" else default  # first message: keep the script-based guess

    async def _format_reply(
        self, nlp: NLPResult, tool_result: ToolResult, history: list[LLMMessage],
        language: str, group: str, settings,  # type: ignore[no-untyped-def]
        known_reference: str | None = None,
        industry: str | None = None,
        instructions: str | None = None,
        knowledge: list[str] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> tuple[str, int]:
        prompt = build_user_prompt(nlp, tool_result, history, language, known_reference, knowledge)
        try:
            response = await self.llm.complete(
                [LLMMessage("user", prompt)],
                system_prompt=system_prompt_for(industry, instructions),
                max_tokens=max(settings.llm_max_tokens, HOTEL_LIST_MAX_TOKENS) if tool_result.data.get("hotel_options") else settings.llm_max_tokens,
                temperature=settings.llm_temperature,
            )
        except Exception:  # noqa: BLE001 - any provider failure degrades to a canned reply
            logger.exception("LLM call failed; sending fallback reply")
            return FALLBACK_MESSAGES[group], 0
        if usage is not None:
            usage.update(input=response.input_tokens, output=response.output_tokens, model=response.model)
        return response.content, response.input_tokens + response.output_tokens


@lru_cache(maxsize=1)
def get_agent_orchestrator() -> AgentOrchestrator:
    """Process-wide orchestrator (loads NLP models and builds the configured LLM provider)."""
    return AgentOrchestrator()
