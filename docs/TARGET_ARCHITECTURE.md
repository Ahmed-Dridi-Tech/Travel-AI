# Rihla → NexusVoice AI Operations Platform — Target Architecture

Principle: a **modular monolith** (one FastAPI deployable, strict module boundaries, one PostgreSQL) — not microservices. The voice worker stays a separate process (it already is). Modules talk through service interfaces and domain events, never by importing each other's tables. Everything tenant-owned carries `org_id`.

```
app/
  platform/            config, db session, org context, errors, events/outbox, logging, security
  modules/
    identity/  organizations/  customers/  conversations/  agents/  knowledge/
    tools/  workflows/  human_ops/  analytics/  notifications/  industry_packs/
  api/                 thin routers per module (v1)
  voice_agent/         LiveKit worker (separate process, calls the API or the agents service)
```

## Mapping: existing code → target module

| Target module | Maps to today | Status | What must be built |
|---|---|---|---|
| **identity/** | nothing (shared `X-API-Key`, dashboard password) | ❌ new | users, argon2 password hashing, JWT access + rotating refresh tokens, logout/revocation, API keys (hashed, scoped, prefix-shown), RBAC (`roles`, `permissions`), `audit_logs`, auth dependencies (`current_user`, `require_permission("inquiries:approve")`), rate limiting on login |
| **organizations/** | nothing; constants in prompts/templates | ❌ new | `organizations`, `memberships`, org settings (name, brand, timezone, languages, industry pack), `OrgContext` request dependency (from JWT claim or API-key owner), org switcher API, invitation flow |
| **customers/** | the contact data embedded in `inquiries` (`customer_name`, `customer_phone`) and `conversations.session_id` | ⚠️ partial | `customers` table (E.164 phone, name, language, channel identities), merge by phone, link conversations/inquiries, consent flags, timeline query. Reuse `app/core/phone.py` |
| **conversations/** | `Conversation`, `Message` models, repos, `chat_service`, `POST /chat`, history, `ContextStore` | ✅ exists | add `org_id`, channel (web/voice/whatsapp), `agent_id` + `agent_version_id`, status (ai/handed_off/closed), token/cost/latency per message; **move `ContextStore` to Postgres/Redis** so state survives restarts and replicas; `UNIQUE (org_id, session_id)` |
| **agents/** | `AgentOrchestrator`, `ToolRegistry`, `prompts.py`, `LLM` provider abstraction, `contact.py`/`hotels.py` state machines | ⚠️ exists, hard-coded | `agents` + immutable `agent_versions` (instructions, languages, voice, tool allow-list, model, guardrails), runtime that loads a version instead of module constants, per-org prompt/brand/greeting, provider registry (LLM/STT/TTS already abstracted for LLM only), evaluation set per agent |
| **knowledge/** | `faq.py` (hard-coded entries), `destinations` table + `data/destinations*.json` | ⚠️ exists, static | document upload (PDF/MD), chunking, embeddings (reuse sentence-transformers or a hosted embedding API), `pgvector` table, retrieval tool with citations, per-org collections; migrate FAQ + destinations into the first knowledge base |
| **tools/** | `ToolRegistry` + `integrations/` (weather, exchange, TripAdvisor, Amadeus, WhatsApp) | ⚠️ exists, informal | formal `ToolSpec` (name, JSON-schema in/out, required permission, **side-effect class**: read / write-internal / write-external / irreversible, timeout, retry, idempotency key), registry per org, connector framework (REST), secrets per org in an encrypted store; side-effecting tools must pass through workflows/approval |
| **workflows/** | `inquiry.status` (`pending_approval → approved/rejected`) + hand-rolled approval endpoint | ❌ new engine | JSON workflow definitions, triggers (conversation ended, inquiry created, manual, schedule), durable execution in PostgreSQL (`workflow_runs`, `workflow_steps`, `SELECT … FOR UPDATE SKIP LOCKED` worker), human-approval node, retries/backoff, **transactional outbox** |
| **human_ops/** | `web/components/dashboard/pending-approvals.tsx`, `/inquiries` routes, "approved_by" text | ⚠️ exists, single queue | unified inbox, assignment, claim/lock, escalation, human takeover + return-to-AI on a live conversation, tasks/cases, notes, SLA timers, customer timeline, supervisor view |
| **analytics/** | `analytics_service.py`, `GET /analytics`, `dashboard-view.tsx` | ✅ exists | org scoping, token/cost metering from message usage, resolution/handoff/approval-latency metrics, date-range + per-agent filters, materialised aggregates when volume grows |
| **notifications/** | `integrations/whatsapp.py` (Twilio sandbox, sync call in the approve request) | ⚠️ exists, fragile | `notifications` + `outbox` tables, channel adapters (WhatsApp Business API, email, SMS), template registry per org/language, delivery status webhooks, retry, **rejection notice**, opt-out handling |
| **industry_packs/** | everything travel-specific: 8-label intent model, Tunisian gazetteer, flight/hotel tools, hotel flow, FAQ, WhatsApp texts, prompts | ✅ first pack in disguise | extract into `industry_packs/hospitality_travel/` (intents, entities, tools, prompts, FAQ, templates, seed data); a pack is a manifest + assets an org enables; second pack (healthcare appointments) validates the abstraction |

## Cross-cutting design

1. **Org context.** `Depends(get_org_context)` resolves `org_id` from JWT (`org` claim, membership checked) or API key. All repositories take `org_id` as a mandatory argument (no default). Optional PostgreSQL RLS (`SET LOCAL app.org_id`) as a second wall. Background jobs carry `org_id` explicitly.
2. **Events & outbox.** Domain events (`conversation.ended`, `inquiry.created`, `inquiry.approved`, `handoff.requested`) are written to an `outbox` table inside the same transaction as the state change; a worker publishes them to workflow triggers and notification senders. Replaces "send WhatsApp inline after commit".
3. **Idempotency.** Every write tool and every public POST accepts/derives an idempotency key (`(org_id, conversation_id, intent, normalised payload hash)` for inquiries). Fixes duplicate inquiries structurally.
4. **Providers.** `LLMProvider` exists; add `STTProvider` (Whisper local / Deepgram / Cartesia) and `TTSProvider` (Cartesia / ElevenLabs / gTTS fallback) interfaces selected per agent version.
5. **Observability.** Request id middleware, structured JSON logs (the unused `LOG_JSON` flag), per-turn usage rows (tokens, latency, tool, cost), Sentry-style error tracking, `/health` split into `/live` and `/ready` (DB-aware, fails when DB is down).
6. **Security.** Argon2id, short-lived access tokens (15 min) + rotating refresh tokens, per-org API-key scopes, secret encryption at rest for connector credentials, audit log on every state change, PII minimisation + retention settings per org.
7. **Frontend.** Keep Next.js 14 App Router; add `(auth)` routes (login/register/accept-invite), org switcher in the shell, server-side session cookie (httpOnly) replacing `x-dashboard-password`, typed API client generated from OpenAPI.
8. **Deploy.** One API image (Python 3.11 to match the Dockerfile — decide once), one worker image for workflows/outbox, one voice-agent image, Postgres with `pgvector`. Models and artefacts versioned (object storage), not git-ignored files regenerated at build time.

## Dependency rule
`api → modules/*/service → modules/*/repository → platform`. A module may call another module only through its public `service.py`/events. `industry_packs` plug in through registries (`register_intents`, `register_tools`, `register_prompts`), never by being imported by the core.
