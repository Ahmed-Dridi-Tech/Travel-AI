# Rihla — Project Status

**As of:** 2026-11-28 · **Current phase:** Phase 7 complete (deploy config, hard billing, per-org clinic details, real-time push) → next: Phase 8, Redis pub/sub for SSE, pgvector in production, LiveKit voice polish, analytics dashboard
**Branch:** `main` · Phase 7 = 1 commit (`git log --oneline`), not pushed. **Nothing has been deployed**: the files and `docs/DEPLOYMENT.md` are ready for when the agency meeting confirms it.

## Tests
`pytest tests/` (Python 3.10.11, real local PostgreSQL, rolled-back transactions): **1818 collected → 1817 passed · 0 failed · 1 skipped** (`live_amadeus`, needs real keys).
- Before Phase 7: 1718. Phase 7 added **100** in `tests/test_phase7.py`: the deploy files (Dockerfile, `railway.toml`, `.dockerignore`, no secret copied), hard billing (chat 429 and its exact body, a real limit hit one call after the last allowed one, per-organization and per-plan, WhatsApp skipped and marked failed while other organizations' messages still go, a workflow refused before it exists), `GET /billing`, the clinic details (routes, roles, scoping, audit, the three-level fallback, the assistant answering with each organization's own hours), the event bus, the SSE route (headers, `?token=` checked like any token, roles, cap), and every event the inbox publishes.
- Existing tests edited for legitimate changes only: the Phase 6 "enforcement is a TODO" docstring test, and the Phase 0 `railway.json` test, which now describes `railway.toml`.
- Migration `b1c2d3e4f5a6` (five nullable clinic columns on `organizations`): round trip proven, `alembic check` clean. Head = `b1c2d3e4f5a6`.
- Frontend: `tsc`, `next lint`, `next build` clean.
- **Run for real:** the app under uvicorn with a real HTTP stream (the test client cannot hold a stream open): `401` without a token, `401` for a bad `?token=`, `200 text/event-stream` with it, `: connected` first, an event published in the process arrived while another organization's did not, a keepalive followed, and the subscriber was gone after the client left. The throwaway account was removed.
- Gaps: **no Docker here, so the image has not been built** (the Dockerfile follows the repo's existing lean install; `requirements.txt` is what the lean-boot test already proves); the React Flow builder (Phase 6) and the new pages (billing, settings, clinic) have not been driven in a browser; no frontend unit tests.

## What Phase 7 delivered
- **Deployment files:** `Dockerfile` (Python 3.10.11, `requirements.txt`, migrations then `uvicorn` on `$PORT`), `railway.toml` (Dockerfile builder, `/health`, restart on failure ×3; it replaces `railway.json`), `.dockerignore` (no `.env*`, tests, docs, `web/`, models; the destination gazetteer stays in), `docs/DEPLOYMENT.md` (Railway, Vercel, the real variable names, first user, plans, a pre-launch checklist). `/health` already existed.
- **Hard billing:** `BillingService.enforce_limit` (before the work; a failure of the check itself lets the work through and logs). Chat answers **429** `usage_limit_exceeded` with a dashboard path to upgrade and no usage numbers; an over-limit WhatsApp message is not sent and its outbox event fails at once with `usage_limit_exceeded` (no retries, the other events carry on); `trigger_workflow` raises `WorkflowLimitError` before creating the run, and its callers keep the customer's request or the approval and log a warning. `UsageService.record` is unchanged: it still never raises.
- **`GET /billing`:** plan, limits, this month's usage, the next plan up, and the limits of every plan. Dashboard **Facturation** page (plan card, usage bars, the three tiers, "Mettre à niveau" opens an e-mail to contact@nexusvoice.ai) and a "Limite atteinte" toast whenever a dashboard request gets that 429.
- **Per-organization clinic details:** five nullable columns on `organizations`, `GET` / `PATCH /clinic-config` (operator reads, admin changes, partial, blank = NULL, audited by field name), `get_clinic_info` reads organization value → `CLINIC_*` environment → "Non configuré" per field. Dashboard **Paramètres** (new index) → **Clinique** form.
- **Real-time push:** `EventBus` (in-process, per organization, bounded queues, non-blocking publish that never raises, a cap of 50 streams per organization), `GET /events/stream` (operator+, `Authorization` header or `?token=`, keepalive every 15 s), and events published by the inbox service: `conversation.created`, `message.received` (also for each chat turn mirrored into the inbox), `conversation.assigned`, `conversation.resolved`, `conversation.taken_over`. The inbox refreshes at once on an event (and shows "Nouvelle conversation de …"); its polling stays as the safety net.

## Deviations from the Phase 7 brief (and why)
| Brief | Done | Why |
|---|---|---|
| Create `Dockerfile` "if it does not exist" | one existed (Python 3.11, `pip install -e .`, no migrations): **replaced** | the brief's version, adapted below |
| Dockerfile downloads spaCy models | **left out** | `requirements.txt` has no spaCy (the lean image is deliberate: `USE_MOCK_NLP=true`), so the download would only fail silently |
| `railway.toml` | created, and **`railway.json` removed**; the Phase 0 test that pinned it was rewritten | two Railway configs would be two sources of truth |
| `.dockerignore` as listed | plus the `data/` subfolders that are not needed; `data/` itself is **not** ignored | the old file excluded all of `data/`, which would have dropped `destinations_gazetteer.json` that the API reads at run time |
| `/health` "add if missing" | already there (richer: database status) | kept |
| `ALLOWED_ORIGINS` | `CORS_ORIGINS` in the guide | the variable the app reads |
| Chat enforcement "before calling the LLM" | at the top of `POST /chat`, before the orchestrator (so before NLP too) | the cheapest place |
| WhatsApp: "mark failed, return, do not raise" | `enforce_limit` raises inside the handler and `_deliver` marks the event failed without retrying | same outcome (no retries, loop unaffected), one place for the failure bookkeeping |
| `GET /billing` body | the briefed fields **plus `plans`** (every tier's limits) | so the billing page compares tiers without copying the numbers into the frontend |
| Clinic: pass "organization" in the tool context | the registry loads the organization's five fields and passes `context["clinic"]` | the tool should not need an ORM object; it reads only that organization's row |
| EventBus: a full queue marks the subscriber dead | the **event** is dropped, the subscriber stays | removing it would silence the stream while the connection looks open |
| EventBus: `discard` on a list | `remove` with a guard | lists have no `discard` |
| (not in the brief) | cap of 50 open streams per organization | one tenant cannot hold unlimited connections open |
| SSE client reads `localStorage.access_token` and sends `?token=` | the browser opens `/api/events/{org}` on the Next app, which opens the API stream with the Bearer token from the httpOnly cookie | the app keeps no token where a script can read it. The API still accepts `?token=` (validated like any token) for other clients. Hook is `web/lib/use-org-events.ts` (the project's convention), not `web/hooks/` |
| Inbox: prepend / append the new item | an event triggers a short debounced reload | events are published before the request commits; reloading a moment later shows committed data (and covers the rest: previews, order, status) |
| "Link from /dashboard/settings (read it first)" | there was no settings page: a small index was created (Clinique, Facturation); tabs **Facturation** and **Paramètres** added | |
| "Show a toast on any 429" | only the plan-limit 429 (`usage_limit_exceeded`), and only inside the dashboard | the sign-in rate limit also answers 429, and a customer using the public chat must never be told to upgrade |
| Publish `message.received` from `add_message` | also for the chat turns mirrored in (that is where a customer's message comes from); the first copy into a new conversation is silent | otherwise the main case (the customer writes) would not be pushed |

## Known limitations
| Sev | Item |
|---|---|
| High | **The event bus is in the API process.** Run one instance; with two, a dashboard sees only the events of the instance it is connected to (Phase 8: Redis pub/sub). The outbox processor also runs in the process |
| Med | **The demo organization's quota is shared with the public chat** (`ALLOW_UNAUTHENTICATED_CHAT=true`): anyone can use up its monthly calls and the chat then answers 429. Set it to `false` in a real deployment |
| Med | **The image has not been built and nothing is deployed.** `USE_MOCK_NLP=true` means the weaker mock NLP in production unless an image with the `nlp` extra and the models is built |
| Med | Events are published before the transaction commits; a client that fetches the instant it hears one could see old data (the dashboard waits 400 ms). If a request rolls back after publishing, the event was a false alarm |
| Med | A Vercel function cannot keep the stream open forever: it is cut about every 5 minutes and reconnects (polling covers the gap) |
| Med | Plan changes are manual (`UPDATE organizations SET plan = …`); the upgrade button is an e-mail. No payment, no invoices |
| Low | Voice calls through the local brain are only softly checked (a warning); calls through the chat API are enforced |
| Low | Google Calendar is still a stub; BuzzBip is untested against the real API; the React Flow builder and the new pages have not been driven in a browser |
| Low | The access token's one-hour life ends a stream's authorization only at reconnect (the check is at connect time) |

## Next
**Phase 8 — Redis pub/sub for the event bus (several instances), pgvector in production, LiveKit voice integration polish, analytics dashboard.**

---

# Phase 6 (kept for reference)

## Tests
`pytest tests/` (Python 3.10.11, real local PostgreSQL, rolled-back transactions): **1718 collected → 1717 passed · 0 failed · 1 skipped** (`live_amadeus`, needs real keys).
- Before Phase 6: 1550. Phase 6 added **168** in `tests/test_phase6.py`: the graph validator (every rule of the brief, both graph shapes, the engine's own graphs, long chains, "text that looks like code is only data"), the draft / save / publish routes (roles, organization scoping, a live workflow never edited under its runs), usage metering (`record` inserts and upserts, never raises even with a broken session or a foreign-key error, what a chat turn / a WhatsApp send / a workflow run records), the usage routes (shape, period, roles, the admin-only log), plan limits (under / at / over / unlimited, resources, the soft check only logs), and SLA (deadline per priority, overdue count and list, resolved/closed excluded, the route and its roles).
- Existing tests edited for legitimate changes only: the 422 of a broken workflow is now a list of messages (`test_phase3.py`), a new organization's plan is `free` (`test_auth_api.py`), and the table list (`test_models.py`).
- Migration `a9f1c3e5b7d2` (usage tables + `free` as the plan default): round trip proven, `alembic check` clean. Head = `a9f1c3e5b7d2`.
- Frontend: `tsc`, `next lint` and `next build` clean. The builder's canvas ⇄ definition conversion was run on its own (compiled and executed with node): a canvas with every kind of node produces a graph the **real** validator accepts, and the API's own graphs (both shapes, including the built-in approval flow) load, convert back and still validate.
- Gaps: **the React Flow builder has not been driven in a browser** (drag and drop, connecting handles, the panel, toasts); no frontend unit tests; the pgvector path (Phase 2) has still never run on a real pgvector.

## What Phase 6 delivered
- **DAG validator** (`app/services/workflow_validator.py`): `validate_workflow_dag(definition) -> list[str]` (every problem at once) and `WorkflowValidationError`. Known node types, one trigger, every edge pointing at a node, condition and approval branches, a known action on each action node, a delay that waits, approval timeouts, no loop (iterative DFS, the loop path is named), no node that can never run, an end reachable from the start, at most 100 nodes. Validation only: the definition is read as data, never executed.
- **Workflow routes the builder needs:** `POST /definitions` (now `status: draft|active`), `GET /definitions/{id}`, `PUT /definitions/{id}` (a draft in place; an active workflow becomes a new draft version), `POST /definitions/{id}/publish` (archives the previous active version of that name). A broken graph is a 422 whose `detail` lists every problem.
- **Visual builder** (`/dashboard/workflows/builder/{id|new}`, React Flow `@xyflow/react`): 280 px palette (trigger, condition, action, approval, delay, calendar, end; drag or click), canvas, a 320 px sliding config panel per node type, toolbar (back, name, Save draft, Publish, Show JSON), toasts (one per validation error), canvas ⇄ DAG conversion in `web/lib/workflow-graph.ts`, left-to-right layout on load, read-only for non-admins, "Éditeur visuel" link on each workflow and a "Nouveau workflow" button. The JSON is in the page but hidden until "Afficher le JSON" (editable, with an apply button).
- **Usage metering:** `UsageEvent` (log) and `UsageSummary` (month totals, unique per org / year / month / type, `BIGINT`), `UsageService.record` (one savepoint, `INSERT … ON CONFLICT DO UPDATE`, never raises), `get_monthly_summary`, `get_current_month_summary`. Recorded: input and output tokens and one API call per chat turn (in the orchestrator, so voice calls count too), one `whatsapp_message` per delivered outbox message, one `workflow_execution` per run created.
- **Billing plans** (`BillingService`): `PLAN_LIMITS` free / starter / pro exactly as briefed, `get_plan_limits` (unknown plan = free), `check_limit`, `get_usage_report` (used / limit / pct, plus agents, knowledge bases and team members counted live). **Soft enforcement:** each chat turn checks `api_call` and logs a warning when over; nothing is refused.
- **Usage routes:** `GET /usage?year=&month=` (operator+), `GET /usage/events` (admin only).
- **SLA:** `SLAService.set_sla` on conversation creation and on every priority change (urgent 1 h, high 2 h, normal 8 h, low 24 h), `get_overdue_count`, `get_overdue_conversations`, `GET /sla/overdue` (operator+).
- **Dashboard:** `UsageWidget` (bars green < 70 %, yellow 70–90 %, red > 90 %) on the overview; a red overdue badge on the **Boîte de réception** tab and in the inbox header, refreshed every 60 s.
- **Supporting changes:** `ApiError` now keeps the API's `detail`; the `/api/org` proxy relays `PUT` and the `usage` and `sla` resources.

## Deviations from the Phase 6 brief (and why)
| Brief | Done | Why |
|---|---|---|
| DAG keys `next`, `true_next` / `false_next`, `duration_seconds`, `approval_field`; `create_calendar_event` as a node type | the engine's real format: node list (or keyed) with `next`, `on_true` / `on_false`, `on_approved` / `on_rejected` / `on_timeout`, `params.seconds`; calendar is an **action** | what the engine runs is what must be valid; `approval_field` does not exist in the engine, so it is not required. Both shapes of `workflow_graph` are accepted |
| "workflow create and update routes" | create existed; **added** get-by-id, `PUT` and `publish` | there was no update or publish route; draft / publish needed them |
| Update edits the workflow | an **active** workflow is saved as a new **draft version** | `trigger_workflow` / the engine read the definition at run time: editing it in place would change runs in flight |
| `web/app/dashboard/workflows/[workflowId]/builder/page.tsx` | `…/workflows/builder/[workflowId]/page.tsx` | the folder `[executionId]` already exists at that level: Next.js refuses two different parameter names there |
| Trigger select: inquiry_created / manual / schedule | the five triggers the API accepts (no `schedule`) | there is no scheduler; `schedule` would be a 422 |
| Toast component | a small toast stack in the builder | the project has no toast library; none added |
| `Organization.plan` "add column, default free" | the column existed (default `starter`); default changed to `free`; **existing organizations keep their value** | changing the default is what protects new organizations; rewriting existing rows is a decision for you (see limitations) |
| SLA hours high / medium / low | urgent 1 h, high 2 h, **normal** 8 h, low 24 h | the inbox's priorities are low / normal / high / urgent; `medium` is accepted as another name for normal |
| `POST /conversations/{id}/priority` | the existing `PATCH`, which now resets the deadline | the route already existed |
| Record usage in the chat endpoint, `response.usage.*` | recorded in the **orchestrator** from `LLMResponse.input_tokens / output_tokens` | covers chat, the voice agent and tests with one hook; a reply with no model call records the call but no tokens |
| SLA badge "in the sidebar next to Boîte de réception" | on the dashboard tab bar, where the inbox link is | the sidebar has no inbox item |
| (not in brief) | `UsageEvent.extra` is the `metadata` column (SQLAlchemy reserves the name) | same convention as the inbox |

## Known limitations
| Sev | Item |
|---|---|
| High | **Existing organizations keep their old plan value.** Before Phase 6 the column defaulted to `starter`: the demo organization (the only one in the local database) says `starter` and gets the starter limits. Any deployed database would be the same for the organizations created before this migration. **Decided (Phase 7): they stay `starter`**: the demo organization should have generous limits for demos |
| Med | **Billing is soft**: limits are reported and a warning is logged; nothing is refused. Hard enforcement and the upgrade prompt are Phase 7. Only `api_call` is checked per turn |
| Med | **The React Flow builder is not browser-tested** (build, types, lint and the conversion logic are) |
| Med | **Google Calendar is still a stub**; `CLINIC_*` are still global; no real-time push |
| Med | Usage is recorded in the caller's transaction (in a savepoint): if the caller rolls back the whole request, its usage is lost. A crash between the model call and the commit loses that turn's count |
| Low | Conversations created before Phase 6 have no `sla_due_at` and are never overdue; a customer reply does not restart the SLA clock; no notification beyond the badge |
| Low | The usage report is by UTC month; there is no history page and no usage UI for the event log |
| Low | The builder keeps one link per way out; it does not lay out new nodes automatically, and an unknown node type in a stored graph is reported and would be lost on save |

## Next
**Phase 7 — Deployment (Railway + Vercel), hard billing enforcement, per-org clinic config, real-time push (SSE or WebSocket).** Before it: create the remote/CI items listed in earlier phases, and decide the plan of the organizations that exist.

---

# Phase 5 (kept for reference)

## Tests
`pytest tests/` (Python 3.10.11, real local PostgreSQL, rolled-back transactions): **1550 collected → 1549 passed · 0 failed · 1 skipped** (`live_amadeus`, needs real keys).
- Before Phase 5: 1338. Phase 5 added **208** in `tests/test_phase5.py`: the AI pause (takeover, resume, resolve, fixed fr/en/ar message, no NLP/LLM while paused, HTTP routes and roles), WhatsApp providers (log, Twilio and BuzzBip over a mocked httpx transport, credentials never in an error or a log, factory, outbox retry), the calendar (log provider, Google stub, factory, the `create_calendar_event` workflow action), industry packs (registry, public API), the healthcare tools (keyword triage, disclaimer on every triage in every language, no LLM, clinic info, appointment booking, routing), whole conversations with the real NLP, and agent versions that name a pack.
- Existing tests edited only for legitimate changes (new enum value, new tools in the registry, Phase 3 logger name and BuzzBip expectation, Phase 4 takeover events).
- Migrations: three new (`f6c2d0a8b4e5` ai_paused, `a7d3e1b9c5f6` industry_pack, `b8e4f2c0d6a7` inquiry type `appointment`), round trip proven, `alembic check` clean. Head = `b8e4f2c0d6a7`.
- Frontend: `tsc` and `next lint` clean.

## What Phase 5 delivered
- **AI pause on takeover:** `inbox_conversations.ai_paused`. Takeover sets it and adds the system message "Un agent humain a pris en charge cette conversation. L'assistant IA est mis en pause." The orchestrator checks it first, before the NLP pipeline: a paused session gets a fixed fr/en/ar message, 0 tokens, and the customer's message is still stored and shown to the agent. `POST /conversations/{id}/resume-ai` (operator+) adds "L'assistant IA a repris."; resolving also resumes.
- **WhatsApp provider abstraction** (`app/integrations/whatsapp_providers/`): `log` (default), `twilio` (REST over httpx), `buzzbip`; `WHATSAPP_PROVIDER` selects. The outbox uses it. Errors are scrubbed of credentials.
- **Calendar** (`app/integrations/calendar/`): `log` provider and a Google stub; workflow action `create_calendar_event` (not idempotent).
- **Industry packs** (`app/industry_packs/`): hospitality (6 tools) and healthcare (appointment booking, clinic info, symptom triage, emergency numbers). `GET /api/v1/industry-packs` and `/{name}` are public; `AgentVersion.industry_pack`; the dashboard version form has a pack selector.
- **Healthcare:** triage is keyword matching only, never an LLM, and always ends with the disclaimer; emergency numbers 190 / 197 / 198 / 193; appointments become `appointment` inquiries awaiting approval, with an inbox conversation and workflow.

## Deviations from the Phase 5 brief (and why)
| Brief | Done | Why |
|---|---|---|
| Pack tool names | the real registry names (`flight_inquiry`, `faq`), plus `create_inquiry` through `effective_tools()` | otherwise a pack agent could collect a request and never save it |
| Healthcare intents from the classifier | a keyword router, used only by agents with explicit healthcare tools | the classifier has no such intents; other agents are unchanged |
| LLM-formatted answers | fixed `direct_reply` texts for triage, emergency, clinic and appointment | medical text must not come from a model |
| Appointment details | name, phone and preferred time through the existing contact collection | no date of birth collected |
| Twilio provider | httpx REST; the older SDK `WhatsAppService` (approval confirmation, `notify_customer`) is untouched | smaller change; both coexist |
| (not in brief) | enum value `appointment` and its migration | the inquiry type is a PostgreSQL enum |

## Known limitations
| Sev | Item |
|---|---|
| Med | **BuzzBip is untested against the real API**: the request shape follows the brief and mocks only |
| Med | **Google Calendar is a stub** (raises with a clear message; Phase 6); use `CALENDAR_PROVIDER=log` |
| Med | **`CLINIC_*` settings are global** environment values, not per organization (per-org in Phase 6) |
| Med | **No real-time push**: the inbox and the board still poll |
| Med | An agent's reply from the inbox is stored but the web chat does not read it back; WhatsApp delivery depends on the provider and a connected inbound channel |
| Low | `http_webhook` is still a stub; no SLA alerting; pgvector path never run on a real pgvector |

## Next
**Phase 6 — Visual Workflow Builder, Usage Metering, Production Monitoring** (plus per-organization clinic config and a real Google Calendar).

---

# Phase 4 (kept for reference)

## What Phase 4 delivered
- **Models + migration `e5b1c9d7f3a4`** (applied, round trip proven, `alembic check` clean; its downgrade also drops the enum types): `teams`, `team_members`, `inbox_conversations`, `inbox_messages`, `tasks`, and `inquiries.inbox_conversation_id`.
- **Conversation service** (`conversation_service.py`): `get_or_create_conversation` (from an inquiry; copies the chat so far), `mirror_chat` (every later turn, idempotent through `source_message_id`), `list_conversations` (status default `open`, priority, assignee, team, channel, search, pages up to 100), `assign_conversation`, `add_message`, `resolve_conversation`, `human_takeover`, priority and tags, `customer_timeline`, and `customer_visible` (what a customer may ever be shown).
- **Takeover** assigns the agent, sets the inquiry to `handled`, and **cancels** the inquiry's workflow if it was waiting for an approval (nobody will approve something a person is handling).
- **Task service** and **team service**; the outbox `task_created` handler is real: a workflow's `create_task` step now makes a task (`source: "workflow"`), tied to its inquiry and inbox conversation, in the same transaction as the event's `delivered` status.
- **API** under `/api/v1/organizations/{org_id}/`: conversations (list, detail, assign, messages, resolve, takeover, priority, tags), `/assignees`, teams (+ members), tasks, `/customers/{phone_or_email}/timeline`. Every route needs an operator or above; team management needs an admin. See `API_REFERENCE.md`.
- **Wiring:** recording an inquiry opens its inbox conversation (savepoint: it never costs the customer's request); each chat turn is mirrored into it (same protection). Voice calls get the same, because they run the same orchestrator.
- **Dashboard:** tabs **Boîte de réception** and **Tâches**; `/dashboard/inbox` (split view, no navigation: list with status tabs, search and priority, thread with customer / agent / AI / system / internal-note styling, compose box with the internal-note toggle, assign dialog, take over, resolve, priority), `/dashboard/inbox/teams`, `/dashboard/tasks` (kanban Ouvert / En cours / Terminé with a create dialog). Refreshes by polling (10 s inbox, 15 s tasks).
- **Fixed on the way:** the dashboard's `/api/org` proxy **dropped the query string**, so every filter, search and page sent from the browser was ignored by the API (the Phase 3 executions filter was affected the same way; nothing used it yet). It also now relays `PATCH` and `204 No Content`.

## Deviations from the Phase 4 brief (and why)
| Brief | Done | Why |
|---|---|---|
| New `Conversation` model (`conversation.py`), `ConversationMessage` | **`InboxConversation` / `InboxMessage`** (`inbox_conversation.py`, `inbox_message.py`) | `Conversation` and `Message` already exist: they are the AI chat store (every session, the customer's history endpoint, the assistant's memory). Putting internal notes, assignment and events there would put them in the customer's history and the LLM's prompts. The inbox conversation is a *case* made from an inquiry; the chat is mirrored into it |
| `Inquiry.conversation_id` → Conversation | **`Inquiry.inbox_conversation_id`** | `inquiries.conversation_id` already exists (NOT NULL, the chat thread) |
| `conversation_id` NOT NULL link; `metadata` attribute | the column is `metadata`, the attribute `extra` | SQLAlchemy reserves `metadata` on declarative classes |
| `Task.created_by_user_id` required | **nullable**, plus `source` (`user` / `workflow`) and `workflow_execution_id` | a task a workflow makes has no user |
| Routes `/conversations`, `/teams`, `/tasks`, `/customers/...`, router in `app/api/router.py` | the same paths under `/api/v1/organizations/{org_id}/`, registered in `main.py` | the repo's convention (as in Phase 3); a user of another organization gets 403, a foreign id inside their own organization 404 |
| "After the AI response is added: `add_message(sender_type="ai")`" in chat | the chat turn is **mirrored** (copied by `source_message_id`) after it is saved | the chat store stays the single place a turn is written; the copy cannot double or drift |
| Takeover sets the inquiry to `handled` | yes, **and cancels a workflow waiting for its approval** | otherwise the workflow would wait for 48 h on an inquiry nobody can approve any more, then fail |
| `list_conversations` default order only | status defaults to **open** (as the brief's route test says); `assigned` / `resolved` / `all` on request | the tabs of the inbox |
| System messages "Assigned to <name>" | stored in English as written in the brief, with `metadata.event`; the dashboard shows them in French | one language for the audit trail |
| (not in the brief) | `GET /assignees`, team `include_inactive`, `POST /conversations/{id}/…` also on resolved conversations | the pickers need the people; a note after a resolution is useful |
| Sidebar links | two **tabs** (Boîte de réception, Tâches) beside the others | the dashboard's sections are tabs |

## Known limitations
| Sev | Item |
|---|---|
| High | **An agent's reply is stored but not sent to the customer**: no channel is connected (WhatsApp / BuzzBip arrive in Phase 5), and the web chat does not read the inbox |
| High | **The AI keeps answering after a human takes over**: takeover assigns the case and marks the inquiry `handled`, but the chat assistant is not paused for that conversation. A customer writing again gets the assistant's answer next to the agent's |
| Med | **No real-time push**: the inbox and the board refresh by polling (10 s / 15 s) |
| Med | **`is_internal` is enforced in one place** (`customer_visible`), and no customer-facing route reads the inbox yet; the guarantee is tested for that function and for the chat history, but a future customer-facing route must use it (Phase 5) |
| Med | **No SLA alerting**: `sla_due_at` is stored and never read |
| Low | A chat that records two inquiries (a flight and a hotel) gets two inbox conversations, and **both mirror the whole chat**, so the same customer line appears in each |
| Low | No endpoint to close (`closed`) or set `pending`; resolve, and a new customer message reopening it, are the only status changes besides assignment. No way to edit or delete a message, a team, or a task |
| Low | The customer timeline is an API only (no dashboard page yet) |
| Low | BuzzBip provider, `http_webhook`, and the missing workflow editor from Phase 3, and pgvector from Phase 2, are still open |

## Next
**Phase 5 — Integrations + Industry Packs:** BuzzBip (so replies reach customers and the rejection notice is delivered), Google Calendar, hospitality and healthcare packs. Before it, decide what an agent's takeover should do to the AI in that conversation, and create the remote/CI/pgvector items listed in earlier phases.

---

# Phase 3 (kept for reference)

**As of:** 2026-11-27 · workflow engine complete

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
