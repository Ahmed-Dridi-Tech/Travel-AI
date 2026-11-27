# Rihla — Project Status

**As of:** 2026-11-27 · **Current phase:** Phase 3 complete (workflow engine) → next: Phase 4, Human Operations Inbox
**Branch:** `main` · Phase 3 = 2 commits (models and migration, then the engine; `git log --oneline`)

## Tests
`pytest tests/` (Python 3.10.11, real local PostgreSQL, rolled-back transactions): **1215 collected → 1214 passed · 0 failed · 1 skipped** (`live_amadeus`, needs real keys).
- Before Phase 3: 1074. Phase 3 added **141**, all in `tests/test_phase3.py`: the condition evaluator (injection attempts included), the graph validator and its two accepted shapes, triggering and idempotency, walking every node type, the human decision, retries and the sweeper, the action handlers, the outbox processor (delivery, back-off, three failures, `FOR UPDATE SKIP LOCKED`, due times), the routes (roles, tenant isolation, filters, decisions) and the inquiry integration.
- The earlier suite passes; `tests/conftest.py` now switches off background task start-up and the outbox loop for every test.
- Frontend: `tsc` and `next lint` clean. Run end to end against the live API and the Next server: a real chat recorded an inquiry, the demo organization's workflow started and parked at its approval, the existing dashboard endpoint approved it and the execution completed; the new Workflows pages were driven in a browser (sign-in, approve with the optimistic update, executions table, step timeline, mobile width). Test data removed.
- Gaps: no frontend unit tests; the outbox lock is tested by its SQL and a mocked second worker, not by two real workers; **the pgvector code path (Phase 2) has still never run on a real pgvector**.

## What Phase 3 delivered
- **Workflow engine** (`app/services/workflow_engine.py`, `workflow_graph.py`): a durable engine on PostgreSQL. Node types: `trigger`, `condition`, `action`, `human_approval`, `delay`, `end` (six types). Every node is a stored **step**, written `running` and committed before its handler runs, and its result and the next node are committed in one transaction; a completed step never runs again. A failing handler is retried after 30 s, then 60 s, then the execution is `failed`. One worker advances an execution at a time (a lease under `FOR UPDATE SKIP LOCKED`). Triggers are idempotent per key. A finished execution is never walked again.
- **Conditions** are parsed, not evaluated: a path, an operator (`== != > >= < <= in, not in, contains`) and a literal. `eval` and `exec` are never used, and an unparseable expression is simply false. `context.x` reads the trigger payload and earlier steps' outputs.
- **Actions** (`workflow_actions.py`): `send_whatsapp`, `create_task` and `http_webhook` write an outbox event in the step's transaction (nothing is sent from the engine, and the engine never calls a URL); `update_inquiry_status` uses the same transition guard as the dashboard (`inquiry_rules.py`); the built-in `inquiry.*` and `notification.internal` steps run the demo organization's Inquiry Approval workflow.
- **Inquiry integration:** recording an inquiry (an agent flight request, or the hotel the customer picked) triggers the organization's `inquiry_created` workflow inside a savepoint, so a workflow failure never costs the customer's request; an organization with no workflow behaves exactly as before. Approving triggers `inquiry_approved`. When an inquiry's workflow is waiting for a human, approving or rejecting on the existing dashboard endpoint **is** that approval (one decision, not two); the response keeps its shape.
- **Outbox processor** (`app/workers/outbox_processor.py`, started in the API's lifespan): every 10 s, one event per transaction, selected `FOR UPDATE SKIP LOCKED`; delivered, or retried after 30 s / 60 s, `failed` on the third failure. Handlers: `whatsapp_message` (`WHATSAPP_PROVIDER=log` logs it with the number masked; `buzzbip` is a stub), `task_created` and `http_webhook` (stubs), `notification.internal`, `resume_workflow` (a delay is over), `workflow.start`. Each pass also runs the workflow sweeper: it restarts executions whose lease or retry time passed and rejects approvals whose time ran out.
- **API** (`/api/v1/organizations/{org_id}/workflows/...`): create and list definitions, list and read executions, list pending approvals (with the inquiry), decide an approval. See `API_REFERENCE.md`.
- **Dashboard:** a **Workflows** tab (`/dashboard/workflows`: definitions, executions, pending approvals with Approve / Reject) and an execution page with the step timeline (`/dashboard/workflows/[executionId]`).
- **Migration `d4a0b8c6e2f3`:** `outbox_events.delivered_at` (nullable, reversible, `alembic check` clean). The Phase 3 tables came with `c3f9a7e2d5b1`.

## Deviations from the Phase 3 brief (and why)
| Brief | Done | Why |
|---|---|---|
| Routes at `/workflows/...`, router in `app/api/router.py` | `/api/v1/organizations/{org_id}/workflows/...`, registered in `main.py` | every other organization route is under the organization and uses `require_role`; there is no `router.py`. A user of another organization gets 403 in the path, 404 for an id inside their own |
| `inquiry_service.py` | the hook is in `ToolRegistry` (where inquiries are recorded) and in the inquiry routes | there is no such service; the shared rules are in `app/services/inquiry_rules.py` |
| Models with `org_id`, `output`, `decided_by_id` | the committed models (`organization_id`, `output_data`, `decided_by`) | the brief said not to recreate them |
| Definition JSON keyed by node id with `next_node`, `true_node`, `condition_expr`, `action_type`, `timeout_seconds`, `delay_seconds` | **both** that shape and the committed list shape (`next`, `on_true`, `expression`, `action`, `timeout_hours`) are accepted; one is normalized into the other | the demo organization's seeded workflow is in the list shape |
| `resume_after_approval(db, execution_id, approved)` | the engine object takes `approved: bool`; the module function takes `"approved"`/`"rejected"` plus the decider | the dashboard route needs the decider's name and the phone correction |
| Event type `whatsapp_message`, status `processing`, `delivered_at` | `whatsapp_message` (and the committed `whatsapp.send`) accepted; no `processing` status (the row lock is held while the handler runs); `delivered_at` added | a status for "being worked on" adds nothing when the lock does the job, and a crash would leave it stuck |
| Engine tests "with in-memory mocks, no real DB" | the real test database, rolled back | the engine's guarantees are transactional; a mock cannot show them. The evaluator and graph tests need no database |
| Tab labels in English; link in the sidebar | French labels (Définitions, Exécutions, Approbations en attente); a **Workflows** tab beside Agents and Connaissances | the dashboard is French and its sections are tabs, not sidebar entries |
| "Every WhatsApp message goes through the outbox" | the customer's confirmation after an approval is still sent at once by the built-in `inquiry.notify_customer` step (Twilio), as before; new `send_whatsapp` steps and the rejection notice use the outbox | keeps the working Twilio confirmation; the rejection notice (an open item since Phase 0) now exists, as a log-only outbox message until a provider is set |

## Known limitations
| Sev | Item |
|---|---|
| Med | **BuzzBip provider is a stub** (Phase 5): with `WHATSAPP_PROVIDER=buzzbip` every message fails three times and ends `failed`. The default `log` provider only logs, so outbox WhatsApp messages (the rejection notice, `send_whatsapp` steps) are **not delivered to anyone yet** |
| Med | **`http_webhook` is a stub** (Phase 5): the event is queued and logged; no URL is called |
| Med | `create_task` is a stub until Phase 4 |
| Med | **pgvector is not on the production database** (and has never been tested, see Phase 2) |
| Med | A workflow definition can only be created through the API (admin): the dashboard lists definitions but has no editor, and a definition cannot be edited or archived (a new one with the same name is its next version) |
| Low | The outbox processor runs inside the API process: several API instances each run it (safe, rows are locked and skipped) but there is no separate worker yet |
| Low | The voice agent's `LocalBrain` creates executions without starting them; the API's outbox processor picks them up within about 10 s |
| Low | An approval timeout follows the node's `on_timeout` branch, or its rejection branch when there is none; there is no reminder before it |
| Low | The Phase 2 items below are still open |

## Next
**Phase 4 — Human Operations Inbox:** conversations a person must take over, tasks (`create_task` becomes real), assignment, and replies from the dashboard. Before it: create a remote and push (none exists), CI, and a pgvector database.

---

# Phase 2 (kept for reference)

**As of:** 2026-11-28 · AI workforce abstraction complete

## Tests
`pytest tests/` (Python 3.10.11, real local PostgreSQL, rolled-back transactions): **1074 collected → 1073 passed · 0 failed · 1 skipped** (`live_amadeus`, needs real keys) · 280 s.
- Before Phase 2: 968. Phase 2 added **106**: `test_knowledge_service.py` 26 (upload, processing of txt/md/pdf/docx, search, isolation, soft delete; one test runs the real multilingual model), `test_agent_service.py` 47 (agents, versions, publishing, validation, active version, the tool catalogue), `test_agent_runtime.py` 15 (a published version in the orchestrator), `test_agent_api.py` 13 and `test_knowledge_api.py` 13 (routes, roles, tenant isolation). The earlier suite passes **unmodified** (the only edit to an old test is the table list in `test_models.py`).
- Frontend: `tsc` and `next lint` clean; the flow was also run end to end against a live API and the Next server with the real embedding model (register, upload, processing, create agent, publish, chat), then the test data was removed.
- Gaps: no frontend unit tests; **the pgvector code path has never run against a real pgvector** (this database does not have the extension).

## What Phase 2 delivered
- **Models + migration `b2e8d4f6a1c3`** (applied, reversible, `alembic check` clean): `agents`, `agent_versions`, `knowledge_bases`, `knowledge_documents`, `knowledge_chunks`; the demo organization's published **Rihla v1** (current prompt, greeting, every tool). Dump taken first; round trip verified.
- **Agents:** configuration is versioned. A change is a new numbered draft; publishing locks it (there is no method that edits a published version), activates the agent and writes `agent.version.published` to the audit log. Knowledge bases of other organizations cannot be attached. Config is validated (known tools, languages, memory limits).
- **Runtime:** chat (and the voice worker) run the organization's active version: its instructions (platform rules appended unless the prompt already carries them), enabled tools (a disabled tool does not run; `create_inquiry` gates recording), memory (`turns`, `rescue`), primary language and knowledge bases. No published version = the built-in behaviour (the demo organization runs its seeded version; `AGENT_INDUSTRY` is still the fallback).
- **Knowledge:** upload (pdf, md, txt, docx; 10 MB; extension and magic-byte checks; path-safe storage under `data/uploads/<org>/<doc>/`), background processing (400-token chunks, 50 overlap, embeddings), search that is always filtered by organization. Relevant passages reach the prompt, and a question the travel classifier calls out of domain is answered from them instead of the canned reply.
- **Tool registry:** `ToolDefinition` (schema, side effect, auth, timeout), `TOOL_REGISTRY` with 7 tools, `get_enabled_tools()`, intent mapping, enforced timeouts (never on writes), `GET /organizations/{id}/tools`.
- **API:** agents, versions, publish, active, knowledge bases, documents (upload, status, soft delete). Members read; operators create and upload; admins publish and delete.
- **Frontend:** `/dashboard/agents`, `/dashboard/agents/[id]`, `/dashboard/agents/[id]/versions/new`, `/dashboard/knowledge` (drag and drop, status badges, refresh every 5 s while processing), tabs over the dashboard, a `/api/org` proxy limited to agents, knowledge-bases and tools.

## Deviations from the Phase 2 brief (and why)
| Brief | Done | Why |
|---|---|---|
| `embedding vector(768)` + ivfflat index | **both**: the migration uses pgvector when the extension can be created, else a `REAL[]` column. This database has **no pgvector** (not installed; the role is not a superuser), so it runs the fallback: embeddings are still generated and stored, ranked in Python (numpy cosine, up to 20,000 chunks per search), and without an embedding model the ranking is by rarity-weighted keywords | the brief's rule: never fail because pgvector is missing. It also keeps embeddings working where the extension is absent. **The SQL for the pgvector branch (`<=>`, `CAST(... AS vector)`, ivfflat) is written but untested on a real pgvector** |
| "skip embedding generation with a warning" without pgvector | embeddings are generated and stored as arrays; generation is skipped (with a warning) only when no embedding model is available | search quality; the model is local and already installed |
| `knowledge_chunks` columns as listed | + `is_active` | "marks chunks inactive" on delete needs a flag |
| chunk with tiktoken | word-count chunking (400 tokens ≈ 300 words, 50 ≈ 37 words) | tiktoken downloads its encodings at first use: chunk boundaries would depend on the network |
| `asyncio.create_task()` after the response | FastAPI `BackgroundTasks` | the same (runs after the response, in the same loop) but the task is kept alive and the tests can run it deterministically |
| Demo seed `enabled_tools`: 5 names | 7: + `destination_info`, `create_inquiry` | with only the five, the demo organization would lose destination facts and the ability to record requests: the seed must mirror today's behaviour |
| "Cannot publish another org's version → 403" (service) | service: `NotFoundError`; API: 403 when the caller names an organization they are not in, 404 for a foreign id inside their own | an id of another tenant should not be confirmed to exist |
| `AgentOrchestrator(agent_version=...)` | constructor accepts it, and `process(..., agent_version=)` per call | the orchestrator is one shared object for all organizations; a per-call version is what makes it multi-tenant |
| Instructions = the whole system prompt | + platform rules appended unless the prompt already contains TOOL_DATA (the built-in one does) | an organization can change what its agent says, not drop "facts only from the data" |
| `python-docx` / `pypdf` "if installed" | added to `pyproject.toml` and `requirements.txt` | uploads of those types are advertised in the UI |

## Known issues / follow-ups
| Sev | Item |
|---|---|
| High | pgvector branch untested on a real pgvector (see above) |
| Med | The intent classifier only knows travel intents: a clinic question is answered from the documents when the classifier is unsure (out of domain), but a confident wrong travel intent (e.g. "is the clinic closed on Sunday?" read as a hotel request) still runs that travel tool. Per-agent intents/LLM routing is the Phase 2 follow-up |
| Med | Processing runs inside the API process: a restart while a document is `pending`/`processing` leaves it stuck (no sweeper yet). Documents are processed one at a time per request, in the web server's thread pool |
| Med | `language_config.supported` is stored and shown but not enforced; only `primary` changes behaviour (the fallback language) |
| Med | The agent's greeting is spoken by the voice worker for non-demo organizations, but the web chat still shows its own welcome text |
| Med | Voice through the HTTP brain (LiveKit Cloud image) still answers as the demo organization (no per-organization API key yet) |
| Low | `evaluation_score` is stored, never computed; no endpoint to archive an agent, rename or delete a knowledge base; scanned PDFs need OCR; the page-by-page chunking means a passage never spans two pages |
| Low | Earlier items still open: logout/refresh revocation, rejection WhatsApp notice, `/health` always 200, no git remote, in-memory rate limiters |

## Next actions (in order)
1. Create a remote and push (none exists); CI: pytest, `alembic upgrade head` on an empty DB, `alembic check`, web lint/build.
2. Run the migration on a database that **has** pgvector and run `test_knowledge_service.py` there (the vector path), or install the extension locally.
3. Phase 3: workflows and a transactional outbox (document processing and WhatsApp are the first candidates for a durable queue instead of in-process tasks).
4. Per-agent intents (or LLM tool-calling behind a flag) so non-travel agents do not depend on the travel classifier.

## Documents
`CURRENT_STATE_AUDIT.md` (Phase 0 findings: several are fixed, see below) · `TARGET_ARCHITECTURE.md` · `DATABASE_DESIGN.md` · `API_REFERENCE.md` · `TECHNICAL_DECISIONS.md` · `IMPLEMENTATION_ROADMAP.md` · this file.

---

# Phase 1 (kept for reference)

## What Phase 1 delivered
- **Models + migration `a1d7c3e5b9f2`** (applied to the dev database, reversible, `alembic check` clean): organizations, users, memberships, api_keys, audit_logs; `org_id` NOT NULL on conversations, inquiries, destinations, feedback; the fixed **Demo Agency** organization (`00000000-0000-0000-0000-000000000001`, constant `DEMO_ORG_ID`) owns everything that existed before. `destinations.slug` is now unique per organization.
- **Auth:** `/api/v1/auth/{register,login,refresh,logout,me}`, bcrypt passwords, access (60 min) and refresh (7 days) JWTs, login/sign-up rate limits, audit trail.
- **Organizations:** `/api/v1/organizations` (create, read, update, members, API keys: full key shown once, only its SHA-256 stored). Roles owner / admin / operator / viewer.
- **Tenant isolation:** chat, history, voice token, analytics and inquiries resolve the organization from a JWT (`X-Org-Id` / body `org_id` when the user has several), an organization `X-API-Key`, the legacy `ANALYTICS_API_KEY` (demo organization), or nothing (public chat: demo organization while `ALLOW_UNAUTHENTICATED_CHAT`). Repositories and every analytics query take an explicit `org_id`; the agent's session memory is per (organization, session); another organization's inquiry is a 404, a forged `X-Org-Id` a 403; production without credentials is a 401.
- **Frontend:** `/auth/login`, `/auth/register`, httpOnly session cookies, middleware that protects `/dashboard` and renews the access token, org name and switcher in the dashboard, sign-out. The shared dashboard password is gone.
- **Scripts:** `seed_destinations.py` / `seed_demo_data.py` accept `--org-id`; `create_demo_user.py` creates `demo@rihla.ai` (owner of Demo Agency).

## Deviations from the Phase 1 brief (and why)
| Brief | Done | Why |
|---|---|---|
| `python-jose`, `passlib[bcrypt]` | **PyJWT** (already a dependency of livekit-api/twilio) and **bcrypt** directly | python-jose has known JWT CVEs; passlib 1.7 breaks with bcrypt 5. Function names and behaviour are as specified |
| API key stored as a bcrypt hash | **SHA-256** of the key; `key_prefix` = first 8 *random* characters | the brief also says "hash the key and look it up", which bcrypt (salted) cannot do; keys carry 190 random bits, so a fast hash is safe. Every key starts with `rihla_live_`, so the prefix is taken after it |
| `batch_alter_table` "for SQLite" | used, but the schema is PostgreSQL-only (ARRAY, JSONB, enums) | the tests run on PostgreSQL, as before |
| Approving an inquiry of another organization: 403 | **404** (a forged `X-Org-Id` for an organization you are not in: 403) | an id from another tenant should not even confirm that it exists |
| "GET /conversations from org B" | tested through `/chat/{id}/history`, analytics and the repositories | no such endpoint exists in the API |
| Approver name typed in the dashboard | the decider is the signed-in user's name; `approved_by` in the body is honoured only for API-key callers | the free-text name was forgeable |
| `getSession()` and `logout()` both in `lib/auth.ts` | `getSession()` in `lib/auth.ts` (server), `logout()` in `lib/auth-client.ts` (browser) | a file cannot mix `next/headers` with client code |
| Repositories always filter by an explicit `org_id` | repository methods default `org_id` to the demo organization; **every request path passes it explicitly** | keeps the 878 existing tests and the seed code working; the isolation tests cover the request paths |

## Incident during the migration (resolved)
While testing the migration I chained commands in one shell line; the first `upgrade` failed (a missing uuid cast, fixed) and the next command in the chain ran `alembic downgrade -1`, which reverted the earlier revision `8c1f5a2d9b47` and dropped `inquiries.customer_name` / `callback_time`. The database had been dumped first; the columns were re-created by `alembic upgrade head` and their one populated row was restored from the dump. Nothing else was lost. (The dump is in the session scratchpad: `travel_ai_before_phase1.sql`.)

## What exists and works
Multilingual chat (fr/en/ar/Tunisian Arabic + Latin) with ML NLP pipeline; weather, exchange, destination info, FAQ; hotel search (TripAdvisor) with offer selection and contact collection (name, phone, callback time); flight/hotel **inquiry capture with human approval** and WhatsApp confirmation (Twilio sandbox); analytics dashboard; Next.js web app; LiveKit real-time voice agent (Whisper STT, Cartesia/gTTS TTS); Railway deploy files.
