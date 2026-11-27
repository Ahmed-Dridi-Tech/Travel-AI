# Rihla — Current State Audit

**Audited:** 2026-11-27 · **Repo:** `C:\Users\Ahmed Dridi\Desktop\travel-ai` · **Git:** 2 commits (`84ff5c6`, `7980247`) on top of which sit **25 modified + 7 untracked files** (uncommitted).
**Method:** every file under `app/`, `alembic/`, `scripts/`, `tests/`, `web/` (app, components, lib), `frontend/` and the root configs was read or outlined. Secrets were not copied into this document.

Legend: ✅ works · ⚠️ works with caveats · ❌ missing / broken

---

## 0. Discrepancies between the handoff doc and the repository

| # | Handoff says | Repository actually has |
|---|---|---|
| 1 | 682 tests passing | **854 collected: 853 passed, 1 skipped** (`live_amadeus` marker), 235 s. The suite grew with the uncommitted contact-collection / hotel / LiveKit work. |
| 2 | (not mentioned) | ❌ **`app/database/models/` is not in git.** `.gitignore` line 8 is `models/`, which matches `app/database/models/` as well as `data/models/`. `git ls-files app/database` lists only `session.py` and `repositories/`. A fresh clone or a Railway build cannot import `app.database.models`. See Risk 0 in the roadmap. |
| 3 | "Claude Haiku via Anthropic API" with tool routing | ✅ Haiku (`claude-haiku-5-5`), but **the LLM never selects tools**. Intent classifier → `INTENT_TO_TOOL` dict → deterministic tool; the LLM only *formats* the result. `LLM_MAX_TOOL_ITERATIONS` is declared and `.env.example`'d but **unused**. `LLM_PROVIDER=gemini` is accepted by the settings `Literal` but `get_llm_provider()` raises for it. |
| 4 | LinearSVC "81.2% F1" | `data/models/intent_evaluation.json`: **accuracy 0.8125 on a 32-sample test set** (128 train). It is accuracy, not F1, and the test set is too small to be a reliable estimate. Algorithm confirmed: `CalibratedClassifierCV(LinearSVC)` over `paraphrase-multilingual-mpnet-base-v2` embeddings. |
| 5 | "Amadeus sandbox decommissioned" | Code still calls `https://test.api.amadeus.com` for **flights** (`app/integrations/amadeus.py`). Hotels moved to TripAdvisor; flights have no replacement. Every Amadeus test is mocked (one live test skipped), so nobody can tell from the suite whether flight search still works. Needs a live check. |
| 6 | Python 3.10.11 | `runtime.txt` = 3.10.11, `.venv` = 3.10.11, but **`Dockerfile` uses `python:3.11-slim`** and `docker-compose` builds it. Two runtimes in use. |
| 7 | "LiveKit EU West" | **Nothing in the repo records the LiveKit region.** `LIVEKIT_URL` is an env var. Cannot be verified from code. |
| 8 | "Voice agent duplicate inquiry (speculative execution)" | The voice layer is already fixed and committed: `TURN_HANDLING["preemptive_generation"] = {"enabled": False}` (in HEAD). What is **not** fixed is the root cause: `ToolRegistry._submit_inquiry` has no idempotency, so any duplicate delivery (HTTP retry, double click, `HttpBrain` retry) still creates a second inquiry. |
| 9 | Quick wins "voice warmup", "contact collection commit" | Both **already implemented in the working tree, uncommitted**: `warmup()` / `LocalBrain.warm_connections()` / greeting pre-render in `livekit_agent.py`; `app/agent/contact.py`, migration `8c1f5a2d9b47`, `tests/unit/test_contact_collection.py` (67 tests, passing) are untracked. They need a commit, not new code. |
| 10 | "13 endpoints" | ✅ 13 FastAPI endpoints (listed in API_REFERENCE.md) plus 4 Next.js proxy routes. |
| 11 | Frontend = Next.js | There are **two frontends**: `web/` (Next.js 14, the real one) and `frontend/` (legacy Streamlit, still wired to `railway.json`-style config and `[frontend]` extra). |
| 12 | `AGENT_INDUSTRY` env var | **Does not exist anywhere** (grep over app, scripts, web, README: no hit). |

---

## 1. Authentication & authorization — ❌ effectively none

| Surface | Mechanism | Verdict |
|---|---|---|
| `POST /api/v1/chat`, `GET /api/v1/chat/{session_id}/history` | none | Anyone can talk to the agent (costs LLM tokens, creates DB rows, can create inquiries). The *session_id is the only secret* guarding a conversation's history, and it is client-chosen. |
| `GET /api/v1/analytics`, `/api/v1/inquiries*` | shared header `X-API-Key` == `ANALYTICS_API_KEY`, compared with `hmac.compare_digest` | ⚠️ **Fails open**: `require_analytics_key` returns without checking when the env var is empty (comment: "open (local development)"). Production does not refuse to start without it. |
| `/api/v1/voice/transcribe`, `/synthesize` | none | CPU-heavy Whisper and outbound gTTS callable by anyone (10 MB cap only). |
| `GET /api/v1/voice/token` | none, but in-memory limiter 10/min per `request.client.host` | ⚠️ Behind a reverse proxy every client may share one IP; limiter is per-process. Token grants are well scoped (one room, mic only). |
| Dashboard (Next.js) | `DASHBOARD_PASSWORD` compared server-side (`timingSafeEqual`) in `web/lib/agency-proxy.ts`; browser sends it in header `x-dashboard-password`; proxy attaches `X-API-Key` | ⚠️ One shared password for every agent; fails closed when unset (good). No users, no sessions, no logout, no rate limit on password guesses. |
| Who approved | `approved_by` is a **free-text field typed in the dashboard** | ❌ Not an identity. The audit trail can be forged. |
| Streamlit dashboard | `DASHBOARD_PASSWORD` in session state | legacy |

Other findings
- `PATCH /inquiries/{id}/status` accepts `pending_approval`, so a decided (approved/rejected) inquiry can be moved back and **decided again** (second approval → second WhatsApp). `_decide` only guards `approve`/`reject`.
- CORS: `allow_methods=["*"]`, `allow_headers=["*"]`; origins from `CORS_ORIGINS` plus regex `https://[a-z0-9-]+\.vercel\.app` (any Vercel project, not just ours).
- No JWT, no users table, no roles, no password hashing anywhere in the backend.

## 2. Multi-tenancy — ❌ single tenant

- No `org_id`/`tenant_id` column on any table (see DATABASE_DESIGN.md).
- Branding is hard-coded: `SYSTEM_PROMPT` ("You are Rihla … Tunisian travel agencies"), voice `GREETING`, WhatsApp templates ("Rihla Travel"), Tunisia time zone `+01:00` in analytics, the 8-label intent model, Tunisian gazetteer and FAQ.
- `ContextStore` (agent session memory) is keyed by `session_id` only and lives in process memory.
- `conversation_repo.get_by_session_id(session_id)` is global: two tenants whose clients pick the same `session_id` would share a conversation.

## 3. Database schema — ⚠️ small and clean, additive-friendly

PostgreSQL 16, async SQLAlchemy 2 over **psycopg 3** (`postgresql+psycopg://`). Naming convention for constraints set in `Base.metadata`. UUID PKs generated client-side (`uuid4`). `utcnow()` is a strictly-increasing clock (works around the 15 ms Windows tick). Tables: `conversations`, `messages`, `inquiries`, `destinations`, `feedback`. Full column list in DATABASE_DESIGN.md.

Quality notes
- `feedback` table exists and has a model, but **no endpoint or service writes or reads it**. Dead schema.
- `conversations.session_id` is indexed but **not unique**; "latest conversation for the session" is the rule.
- `inquiries.destination` stores flights as `"Tunis → Paris"` and the API splits on `" → "` (`to_out`). Stringly-typed; no origin column.
- `inquiries.budget`, `callback_time` are free text.
- `messages` has no token count/model/latency columns; analytics can't compute cost.
- Repository layer (`BaseRepository` + 4 repos) flushes but never commits; commit happens in `get_db` — except `approve`, which commits mid-request on purpose before notifying.
- `get_db` commits after every request, including GETs (harmless, but a wasted round trip).
- No Row-Level Security, no `deleted_at`, no retention policy; customer names/phones are stored in clear text.

## 4. NLP pipeline — ✅ the strongest part

`NLPPipeline.analyze()` = normalizer → language detector → intent classifier → OOD detector → entity extractor; any exception returns a safe OOD result with `ood_reason="pipeline_error"`.

| Component | File | What it does | Notes |
|---|---|---|---|
| Normalizer | `normalizer.py` | Arabic/Latin normalisation | 22 tests |
| Language detection | `language_detector.py` | script rules → Tunisian keyword lists (Arabic script `tun_ar`, Latin `tun_lat`) → fastText `lid.176.bin` | Outputs fr/en/ar/tun_ar/tun_lat/unknown; Tunisian detection is keyword heuristics, not a model. |
| Intent | `intent_classifier.py` + `data/models/*.pkl` | multilingual-mpnet embeddings + calibrated LinearSVC; 8 labels: currency, destination, flight_inquiry, hotel_inquiry, out_of_domain, smalltalk, travel_faq, weather | Trained on **160 hand-written utterances** (`seed_dataset.jsonl`), 128/32 split. |
| OOD | `ood_detector.py` | cosine distance to 12 travel + 8 smalltalk anchors, combined with classifier confidence | Thresholds hand-tuned (`COMBINED_*`, `FAR_DIST`). |
| Entities | `entity_extractor.py` (438 lines) | gazetteer + spaCy `xx_ent_wiki_sm` fallback; dates (absolute/range/relative), travellers, budget, currencies, flight origin/destination, phone | spaCy sometimes tags request words as LOC; blacklist `is_conversational_word` patches it. |
| Mock pipeline | `mock_pipeline.py` | keyword-only replacement used when `USE_MOCK_NLP=true` | **This is what the Railway "lean" deploy runs** — production behaviour differs from the audited ML path. |

Risks: tiny training set; model artefacts are git-ignored (`data/models/`, `*.pkl`, `*.bin`) and regenerated by `scripts/download_models.py` + `scripts/train_intent.py`, so the deployed model is not versioned; first request after boot needs 20–45 s of model loading (pre-loaded in lifespan).

## 5. Agent orchestrator — ⚠️ works, but it is a large hand-written state machine

`AgentOrchestrator.process()` (313 lines) per turn: NLP → context update → **contact-collection** state (name, phone, callback time) → context rescue of weak follow-ups → hotel offer choice ("la deuxième") → hotel detail rescue → persistence → tool → LLM formatting → persistence.

- `ToolRegistry` (601 lines): `get_weather`, `get_exchange_rate`, `get_destination_info`, `submit_flight_inquiry`, `submit_hotel_inquiry`, `get_faq_answer`. Never raises (`ToolResult(success=False)`). Tools have **no declared schema, permission or side-effect class** — a dict literal maps intent → method.
- LLM call: one `complete()` per turn, thinking disabled, effort low, `temperature` not sent (rejected by the API since 2026-10-21). Prompt rules forbid inventing data; the tool block is labelled data-not-instructions (prompt-injection hygiene). OOD replies are canned (no LLM cost).
- Failure handling: LLM exception → canned fallback in the user's language; tool exception → `ToolResult(False)`.
- **State in process memory** (`ContextStore`, max 1000 sessions, hotel offers expire after `OFFER_TTL_SECONDS`): lost on restart, wrong with more than one worker/replica. The same session over text + voice shares it only if both hit the same process.
- Inquiry creation has no idempotency key or dedupe (see Risk 4).
- Hard-coded `DEMO_EUR_TND_RATE = 3.35` and demo weather data are used when API keys are absent (labelled `demo_data_no_api_key`).
- `HISTORY_MESSAGES = 5` turns of history are sent to the LLM.

## 6. Integrations

| Integration | File | State |
|---|---|---|
| Weather (OpenWeatherMap) | `weather.py` | ✅ current + 5-day forecast, 15 min in-memory TTL cache, demo fallback without a key |
| Exchange (ExchangeRate-API) | `exchange.py` | ✅ pair rates, 1 h cache, demo rate fallback |
| Hotels (TripAdvisor Scraper on RapidAPI) | `tripadvisor.py`, `hotel_models.py` | ✅ place resolve → list → detail; 10 min list cache, 1-day detail cache; monthly quota warnings. Free plan quota 1000 requests (per `.env.example`). |
| Flights (Amadeus Self-Service **test** API) | `amadeus.py` | ❓ OAuth2 client credentials against `test.api.amadeus.com`; IATA table is a 30-ish city dict. Skipped silently when keys unset. Live status unverified (see §0.5). |
| WhatsApp (Twilio **sandbox**) | `whatsapp.py` | ⚠️ confirmation on approval only, FR/EN/AR templates, sent inline in the request (thread via `asyncio.to_thread`), no retry, no delivery tracking, no outbox. Customers must first send "join <word>" to the sandbox. Rejections send **nothing**. |
| LiveKit | `voice.py` (token), `voice_agent/` | ✅ token endpoint + separate worker (§10) |
| STT (Whisper base, local) | `stt.py` | ⚠️ needs `openai-whisper` + ffmpeg; **not in `requirements.txt`**, so the lean Railway image answers 503 on `/voice/transcribe` |
| TTS (gTTS) | `tts.py`, `livekit_agent.py` | ⚠️ free Google Translate endpoint, no SLA, robotic, max 500 chars |
| LLM | `integrations/llm/` | ✅ `BaseLLMProvider`, `AnthropicProvider`, `MockLLMProvider` (297 lines, deterministic) — a provider abstraction already exists |

Common: all outbound HTTP uses httpx with timeouts; none has a circuit breaker; caches are per-process.

## 7. API routes
See `API_REFERENCE.md`. Summary: 13 endpoints, 4 of them (analytics + 3 inquiry GETs/PATCHes) behind one shared key that fails open; 8 completely open.

## 8. Frontend

`web/` — Next.js 14.2.35 App Router, TypeScript, Tailwind 3, shadcn-style Radix components (avatar, dialog, scroll-area, badge, button, card, input, table, textarea), recharts, `livekit-client`.

| Page / component | State |
|---|---|
| `/` chat (`chat-view`, `message-bubble`, `chat-input`) | ✅ session id in `localStorage` (`rihla_session_id`), history reload, language-aware speech lang, RTL via `rich-text`/labels |
| `/dashboard` (`dashboard-view`, `pending-approvals`) | ✅ password gate, KPIs, charts, approvals with notes / phone correction / WhatsApp result |
| `/about` | static |
| Voice UI | ✅ mic button starts a LiveKit call (`use-livekit-call.ts`, **untracked**) or falls back to Web Speech (`use-speech-recognition.ts`) when `/voice/token` answers 503; `NEXT_PUBLIC_VOICE_MODE` switch |
| Proxy routes | `/api/analytics`, `/api/inquiries`, `/api/inquiries/pending-count`, `/api/inquiries/[id]/[action]` — password in, API key stays server-side |

Gaps: no login/register/org switcher; the dashboard password is typed into the page and held in client state; no i18n framework (labels in `lib/labels.ts`); **no frontend tests**; the pending badge is refreshed by polling (`use-pending-count.ts`), no websocket/SSE; `web/package.json` and `package-lock.json` are modified but uncommitted.
`frontend/` — legacy Streamlit app (chat, dashboard, voice chat). Still shipped; candidate for deletion.

## 9. Test coverage (854 tests)

| Area | Tests | Notes |
|---|---|---|
| Integration (106) | analytics API 8, chat API 12, inquiry approval 20, inquiry WhatsApp 15, repositories 5, seed demo 3, voice API 12, voice token 25, weather 4, exchange 2 | run against the real dev PostgreSQL inside a rolled-back SAVEPOINT; skipped if DB/schema missing |
| Unit (748) | contact collection 67, hotel unknown city 68, entity extractor 66, hotel flow 58, TripAdvisor 56+5, LiveKit agent 55, WhatsApp 51, tool registry 50, Amadeus 37, language detector 27, mock pipeline 25, normalizer 22, LLM providers 17, context rescue 14, orchestrator 12, integrations HTTP 11, OOD 10, TTS 10, … | |

Strengths: external services are always faked (the conftest blanks Twilio, Amadeus and RapidAPI keys so a test can never spend money or send a message); behaviour-level tests of the conversation flow.
Not tested: any authentication (none exists); the real NLP quality (7 pipeline tests; no accuracy regression gate); Alembic migrations (no upgrade/downgrade test); multi-worker/concurrency; the Next.js app (0 tests); real LiveKit rooms; real Whisper transcription; load. `tests/conftest.py` uses the **developer's** database URL — a misconfigured `.env` points tests at production data (rolled back, but still a connection).

## 10. Voice pipeline

```
Browser ── GET /voice/token ──► JWT (room = chat session_id, mic-only)
Browser ──► LiveKit Cloud ──► voice agent worker (python -m app.voice_agent.livekit_agent)
   STT: Whisper base (local, fr/en/ar auto)  | Deepgram nova-3 (fr/en only) | Cartesia (1 fixed language)
   Brain: LocalBrain (in-process orchestrator + DB) | HttpBrain (POST /api/v1/chat)
   TTS: Cartesia (if key) | gTTS
```
- `AgentSession` uses VAD turn detection, 0.7 s endpointing, `preemptive_generation` **disabled** (committed).
- Replies are cut to 240 chars for speech (`SPOKEN_LIMIT`); TTS language follows the reply language (`tun_ar`→ar, `tun_lat`→fr).
- Warm-up (uncommitted): silent Whisper pass, NLP first-analysis, LLM/DB connection warm on the call's event loop, greeting pre-rendered. `num_idle_processes=2`.
- Whisper has no streaming (`StreamAdapter`), so latency = utterance end + transcription + brain + gTTS round trip.
- The room name becomes the chat session id (≤128 chars) — anyone who knows the id can join that room only with a token minted by `/voice/token` for any id they choose (**no check that the caller owns the session**).
- Cloud image (`app/voice_agent/Dockerfile`) uses the HTTP brain with Deepgram (fr/en, no Arabic) or Cartesia (one fixed language) — neither auto-detects language, so the Arabic/Tunisian promise only holds for the local Whisper deployment (the voice README says the same).

## 11. Ops / deployment

- Railway: Nixpacks, `preDeployCommand: alembic upgrade head`, health check `/health` (always 200; `degraded` when DB down — so a DB outage will not fail the deploy check).
- Lean install (`requirements.txt`) has no ML/Whisper packages → must set `USE_MOCK_NLP=true`.
- Logging: plain text, no request id, no structured/JSON logging despite `LOG_JSON` setting (setting is declared but unused in `lifespan`).
- Secrets: `.env` (git-ignored; `.env.example` tracked, contains placeholders only). No rotation, no secret manager.
- `docker-compose.yml` maps source for `--reload`; Dockerfile `pip install -e .` installs base deps only (no models).
- Git hygiene: 25 modified + 7 untracked files; 2 commits in the history.
