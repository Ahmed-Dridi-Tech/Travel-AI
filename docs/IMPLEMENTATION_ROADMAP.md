# Rihla → NexusVoice — Implementation Roadmap

Adapted to what the audit found (2026-11-27). Estimates assume one developer; "M" = month. Phase 1's definition of done is the one in the brief: **two organizations can use Rihla without seeing each other's data.**

---

## Top 5 architectural risks (+1 found during the audit)

### Risk 0 (new, blocking) — the database models are not in git
- **Problem:** `.gitignore` line 8 `models/` also ignores `app/database/models/`. Only 2 commits exist, and 25 files are modified / 7 untracked on top (contact collection, migration `8c1f5a2d9b47`, `use-livekit-call.ts`, three test files).
- **If ignored:** a fresh clone, CI job or Railway build fails at `import app.database.models`; the migration chain cannot be reproduced; a disk loss loses the schema definition and weeks of work.
- **Fix:** change the pattern to `/data/models/`, `git add app/database/models`, commit the working tree in logical commits, push to a remote.
- **Migration cost:** 0 DB cost, ~1 hour. **Do it before anything else.**

### Risk 1 — No authentication (anyone can call /api/v1/chat)
- **Problem:** chat, history, voice transcribe/synthesize/token are open; agency endpoints use one shared key that **disables itself when unset**; `approved_by` is typed text.
- **If ignored:** token-cost abuse (each chat = an LLM call; each voice token can start a paid agent job), data scraping via `session_id`, forged approvals, no way to attribute an action — and no path to a second customer.
- **Fix:** Phase 1 identity module (JWT + API keys + RBAC + audit log). Interim: public chat gets a per-IP/per-session rate limit and a Turnstile/hCaptcha-style bot check; `ANALYTICS_API_KEY` becomes mandatory when `APP_ENV=production` (refuse to boot).
- **Migration cost:** medium — additive tables, then a FastAPI dependency on every router; the frontend needs login pages. ~2–3 weeks.

### Risk 2 — Single-tenant database
- **Problem:** no `org_id` anywhere; prompts, templates, greeting, time zone, gazetteer are constants; `session_id` is globally scoped and not unique; context store keyed by `session_id` only.
- **If ignored:** every second customer is a fork of the code base, or their data mixes; a session-id collision leaks conversations.
- **Fix:** expand/backfill/enforce migration strategy in DATABASE_DESIGN.md; mandatory `org_id` in repositories; optional RLS; a two-org isolation test on every endpoint.
- **Migration cost:** medium-high but safe because the tables are tiny (5 tables) — cheapest now, much costlier after real data and a second integration layer exist.

### Risk 3 — Secrets handled only through `.env`, no rotation
- **Problem:** one `.env` holds Anthropic, OpenWeather, ExchangeRate, Amadeus, RapidAPI, Twilio, LiveKit and dashboard secrets; `.env` and `web/.env*` exist on the dev machine; `.env.example` is placeholder-only (good); the dashboard password is a single shared string; no per-tenant secret storage (a connector framework will need it); Dockerfile/compose pass `env_file`.
- **If ignored:** a leaked laptop/log = every vendor account; rotating a key means redeploy and downtime; tenants cannot bring their own WhatsApp/Calendar credentials.
- **Fix:** (now) rotate any key that has ever been pasted in chat/tickets, add a startup check that refuses production boot with placeholder values, use the host's secret store (Railway variables); (Phase 2/5) an encrypted `tenant_secrets` table (envelope encryption with a KMS/master key), key-version column for rotation, never log secrets.
- **Migration cost:** low now, medium for per-tenant secrets.

### Risk 4 — Duplicate inquiry creation (speculative execution, no idempotency)
- **Problem:** LiveKit's `preemptive_generation` calls the brain up to 3× per turn; **it is already disabled in `TURN_HANDLING` (committed)**, but `ToolRegistry._submit_inquiry` always `INSERT`s: any retry (HttpBrain timeout, client resend, double click, future workflow retry) makes a second inquiry and a second approval task.
- **If ignored:** the agency approves duplicates, customers get two WhatsApp confirmations, analytics inflate.
- **Fix:** structural idempotency — a deterministic `dedupe_key = hash(org_id, conversation_id, type, destination, dates, travelers)` with a unique partial index over open statuses; return the existing inquiry (same reference) on conflict; accept an `Idempotency-Key` header on `/chat`. Keep preemption off for any agent with side-effecting tools.
- **Migration cost:** low — one nullable column + partial unique index (backfill NULL for history).

### Risk 5 — gTTS in production
- **Problem:** unofficial Google Translate endpoint, no SLA, no commercial licence, robotic voice, 500-char limit; every sentence is a network round trip (0.5–2 s); `/voice/synthesize` is an open proxy.
- **If ignored:** voice demo quality caps conversions; a Google block/format change silences all callers; legal exposure when charging for it.
- **Fix:** TTS provider interface (Cartesia/ElevenLabs/Azure as default, gTTS only as a dev fallback), per-agent voice setting, cache by `(voice, text)`, auth + rate limit on `/synthesize`. Cartesia is already wired in `build_tts()` — it needs a key and a decision.
- **Migration cost:** low (code exists), ongoing per-minute cost to budget.

**Also noted (smaller):** in-memory agent state (breaks with 2 workers); `/health` never fails; lean production image runs the keyword mock NLP; Amadeus flight search unverified; TripAdvisor scraper API (ToS risk); `/status` endpoint can re-open decided inquiries; no migration tests; two Python versions; no frontend tests.

---

## Quick wins before Phase 1 (each < 2 h)

| # | Item (from the brief) | What I found | Remaining work |
|---|---|---|---|
| Q0 | **(new) Fix `.gitignore`, commit everything** | see Risk 0 | 1 h: pattern fix, 4–5 logical commits (contact collection+migration, hotel flow, LiveKit warm-up, web voice UI, tests), push |
| Q1 | **Multi-industry demo support (`AGENT_INDUSTRY`)** | does not exist. Industry text lives in `SYSTEM_PROMPT`, `LANGUAGE_INSTRUCTIONS`, voice `GREETING`/`FALLBACK_REPLY`, WhatsApp `_TEXT`, about page, 8 travel intents. | ≈2 h for a *demo-grade* switch: `AGENT_INDUSTRY=travel\|healthcare` selects a small `IndustryProfile` (brand, system prompt, greeting, FAQ file, WhatsApp wording) loaded by the orchestrator. Intents/tools stay travel until Phase 2 — say so in the demo. |
| Q2 | **Voice warm-up delay** | already coded and tested in the working tree (`warmup`, `warm_connections`, greeting pre-render, 2 idle processes) but **uncommitted** | 0.5 h: commit, measure first-turn latency before/after, document in the voice README |
| Q3 | **Rejection WhatsApp notification** | `reject()` never calls `_notify_customer`; no rejection template exists in `whatsapp.py` | ≈1.5 h: add `send_rejection` + FR/EN/AR templates (no internal notes in the text), return `whatsapp` status in the reject response, 6–8 tests (same pattern as `test_inquiry_whatsapp.py`) |
| Q4 | **Contact collection commit** (`customer_name`, `callback_time`) | implemented and green (67 tests) but `contact.py`, migration `8c1f5a2d9b47`, tests are **untracked**; production DB needs the migration (`railway.json` runs `alembic upgrade head` pre-deploy) | 0.5 h: commit; confirm the migration applies on a copy of prod; smoke-test the dashboard shows name/callback |
| Q5 | Make `ANALYTICS_API_KEY` mandatory in production | fail-open today | 0.5 h: startup validation + test |
| Q6 | Lock down `/inquiries/{id}/status` | can reset decided inquiries | 1 h: transition table + 409 + tests |
| Q7 | Rate-limit `/chat`, `/voice/transcribe`, `/voice/synthesize` | only `/voice/token` is limited | 1.5 h: reuse `RateLimiter`, key on proxy-aware client IP |
| Q8 | Real `/ready` that fails when the DB is down; JSON logs (`LOG_JSON` is declared but nothing reads it) | | 1 h |
| Q9 | Remove dead config (`gemini_*`, `llm_max_tool_iterations`) or implement | | 0.5 h |

---

## PHASE 0 (now): Audit — done
Deliverables: the 7 documents in `docs/`, full test run (853 passed / 1 skipped), risk list, quick wins. Output of this phase also includes **Phase 0.5 — repository hygiene** (Q0, Q4, Q2) which should finish before Phase 1 starts: all work committed, models tracked, pushed to a remote, CI running `pytest` + `alembic upgrade head` on an empty database.

## PHASE 1 (M1): Auth + multi-tenancy foundation
- **Week 1** — `organizations`, `users`, `memberships`, `roles`, `permissions`, `refresh_tokens`, `api_keys`, `audit_logs` migrations (additive); seed system roles; argon2id hashing.
- **Week 2** — JWT register/login/logout/refresh (rotating refresh tokens with reuse detection); `current_user`, `require_permission`; replace `X-API-Key`/`ANALYTICS_API_KEY` with hashed per-org API keys (a one-release compatibility shim that maps the old key to the default org); audit entries on approve/reject/status.
- **Week 3** — `org_id` on conversations, messages, inquiries, destinations (+ feedback): nullable → backfill "Default Organization" → NOT NULL; mandatory `org_id` in every repository; `OrgContext` dependency; `UNIQUE (org_id, session_id)` after dedupe; `ContextStore` keyed by `(org_id, session_id)`; public chat resolves the org from an **org public key / slug** (embed token) rather than trusting the browser.
- **Week 4** — Frontend: login, register, accept-invite, org switcher, httpOnly session cookie, remove `x-dashboard-password`; voice token bound to org + session; roles enforced in the dashboard (owner, admin, operator, viewer).
- **Exit test (automated):** create orgs A and B with users and data; every endpoint called with A's credentials never returns B's rows (list, get by id, analytics, history, voice token); an `operator` cannot manage members; a `viewer` cannot approve; forged `approved_by` ignored (taken from the token).
- Risks: session-id migration, JWT clock/rotation bugs, dashboard UX churn.

## PHASE 2 (M2): AI Workforce abstraction
- `agents` + immutable `agent_versions` (instructions, language policy, model, voice, tool allow-list, guardrails, greeting); publish/rollback; the orchestrator loads a version instead of module constants (`prompts.py`, greeting, WhatsApp wording become the "travel pack" defaults).
- Knowledge base: upload PDF/MD → chunk → embed → `pgvector`; retrieval tool with citations; migrate `faq.py` and destinations as the first collection.
- Tool registry formalisation: `ToolSpec` (JSON schema, permission, side-effect class, timeout, idempotency); write tools gated; add LLM tool-calling next to intent routing behind a feature flag, same "facts only from tools" rule.
- Provider abstraction for STT/TTS (LLM already done); per-agent selection; replace gTTS as default (Risk 5).
- Agent test harness: golden conversations replayed on every version before publish.
- **Target:** a tenant configures its own agent (name, instructions, knowledge, tools) without code.

## PHASE 3 (M3): Automation engine ("Rihla Flow")
- `workflow_definitions` (JSON schema, versioned), triggers (conversation ended, inquiry created, manual), `workflow_runs`/`workflow_steps` in PostgreSQL, worker using `FOR UPDATE SKIP LOCKED`, retries with backoff, resumable after crash.
- Human approval node replaces `pending_approval`/`/approve` logic (inquiry approval becomes the first workflow); approvals carry the real user id.
- **Transactional outbox** for notifications (WhatsApp now, email/SMS later) with delivery status and the rejection notice (Q3).
- Idempotent steps (Risk 4 generalised). **Target:** a conversation triggers a recoverable workflow; killing the worker mid-run loses nothing.

## PHASE 4 (M4): Human Operations inbox
- Unified inbox replacing the pending-approvals list; assignment, claim, escalation, SLA timers.
- Human takeover on a live conversation (agent stops answering, operator replies via the same channel) and return-to-AI.
- Tasks and cases; customer timeline across web/voice/WhatsApp (needs `customers`); internal notes; live supervision (read-only join to a LiveKit room / live transcript).

## PHASE 5 (M5): Integrations + industry packs
- Generic REST connector framework (auth, mapping, retries, per-org secrets); WhatsApp Business API (replace Twilio sandbox); Google Calendar connector.
- Extract the travel logic into `industry_packs/hospitality_travel`; build the healthcare pack (appointment booking) as the proof the abstraction holds; decide the licensed supply source for flights/hotels (Risk: scraper API).

## PHASE 6 (M6): V1
- Visual workflow builder (frontend), usage metering (tokens, STT/TTS minutes, messages) per org, billing foundations (plans, limits, invoices export), production deployment automation (IaC, staging, migrations gate, backups/restore drill), external security review (authz tests, secrets, PII retention, dependency audit), load test of chat and voice.

## Cross-phase rules
CI from Phase 0.5 (pytest, ruff, mypy, `alembic upgrade head` + `alembic check`, frontend lint/build); every new endpoint ships with an isolation test; no destructive migration without a documented rollback; feature flags for anything that changes agent behaviour; one Python version everywhere.
