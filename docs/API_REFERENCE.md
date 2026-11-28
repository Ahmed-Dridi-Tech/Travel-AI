# Rihla — API Reference

> **Updated for Phase 1 (2026-11-28).** The sections below describe the API as audited in Phase 0; where Phase 1 changed it, this block wins.
>
> **Who is calling.** Every endpoint now resolves an organization (`app/core/dependencies.py`): `Authorization: Bearer <JWT>` (`X-Org-Id` or body `org_id` when the user belongs to several organizations), or `X-API-Key: rihla_live_...` (an organization key), or the legacy shared `ANALYTICS_API_KEY` (the demo organization), or nothing. Nothing is accepted for the agency endpoints in production; for the public ones (chat, history, voice token) nothing means the demo organization while `ALLOW_UNAUTHENTICATED_CHAT=true`.
>
> | Endpoint | Auth now |
> |---|---|
> | `POST /api/v1/chat`, `GET /api/v1/chat/{id}/history`, `GET /api/v1/voice/token` | JWT, organization key, or none (demo organization). Scoped to the organization; the chat body gained an optional `org_id` |
> | `GET /api/v1/analytics`, `GET/PATCH /api/v1/inquiries*` | JWT (role operator or above), organization key, or the legacy key. Scoped to the organization; another organization's inquiry is 404; the decider is the signed-in user |
> | `POST /api/v1/voice/transcribe`, `/synthesize`, `GET /voice/health`, `GET /health` | unchanged (open) |
> | `POST /api/v1/auth/register` (201), `/login`, `/refresh`, `/logout`; `GET /api/v1/auth/me` | new. Register and login are rate limited (429); 409 for a duplicate e-mail; login answers the same 401 for an unknown e-mail and a wrong password |
> | `POST /api/v1/organizations`; `GET/PATCH /organizations/{id}`; `GET /organizations/{id}/members`; `POST/GET /organizations/{id}/api-keys`; `DELETE /organizations/{id}/api-keys/{key_id}` | new. Member of the organization (403 otherwise); changes and API keys need admin or owner |
>
> Voice rooms: the token's room is the session id for the demo organization and `<org id>__<session id>` for any other; `__` is not allowed in a session id (422). Response schemas never contain `hashed_password` or `key_hash`; the full API key appears only in the `POST .../api-keys` response.

> **Phase 2 (2026-11-28).** New, all under `/api/v1/organizations/{org_id}` (caller must be an active member: 403 otherwise; an id of another organization is 404):
>
> | Endpoint | Role |
> |---|---|
> | `POST /agents` (201) · `GET /agents` | operator+ · any member (list has `version_count`, `active_version`) |
> | `POST /agents/{agent_id}/versions` (201, a draft) · `GET /agents/{agent_id}/versions` (newest first) | operator+ · any member |
> | `POST /agents/{agent_id}/versions/{version_id}/publish` (409 if already published) | admin+ |
> | `GET /agents/{agent_id}/versions/active` (404 while only drafts exist) | any member |
> | `GET /tools` (the tool catalogue: schema, side effect, timeout) | any member |
> | `POST /knowledge-bases` (201) · `GET /knowledge-bases` | operator+ · any member |
> | `POST /knowledge-bases/{kb_id}/documents` (multipart `file`; pdf, md, txt, docx; 10 MB; 201 `pending`, processed afterwards) | operator+ |
> | `GET /knowledge-bases/{kb_id}/documents` · `GET .../documents/{doc_id}` (`status`: pending, processing, ready, failed; `chunk_count`, `error_message`) | any member |
> | `DELETE .../documents/{doc_id}` (soft: `failed`, "Deleted"; passages stop being searched) | admin+ |
>
> `POST /api/v1/chat` now answers with the organization's published agent: the response gained `agent_version` (None = built-in behaviour). Errors: 413 file too large, 422 unsupported/empty/invalid file or configuration.

## Phase 0 reference (as found, 2026-11-27)

Base: FastAPI app `app.main:app`, OpenAPI at `/docs`. "Agency key" = header `X-API-Key` matching `ANALYTICS_API_KEY`; **when that variable is empty the check is skipped** (fail-open). All JSON unless noted. Errors use FastAPI's `{"detail": ...}`.

| # | Method + path | Auth |
|---|---|---|
| 1 | `POST /api/v1/chat` | none |
| 2 | `GET /api/v1/chat/{session_id}/history` | none |
| 3 | `GET /api/v1/analytics` | agency key (fail-open) |
| 4 | `GET /api/v1/inquiries` | agency key |
| 5 | `GET /api/v1/inquiries/pending-count` | agency key |
| 6 | `PATCH /api/v1/inquiries/{id}/approve` | agency key |
| 7 | `PATCH /api/v1/inquiries/{id}/reject` | agency key |
| 8 | `PATCH /api/v1/inquiries/{id}/status` | agency key |
| 9 | `POST /api/v1/voice/transcribe` | none |
| 10 | `POST /api/v1/voice/synthesize` | none |
| 11 | `GET /api/v1/voice/token` | none (10 req/min/IP, in memory) |
| 12 | `GET /api/v1/voice/health` | none |
| 13 | `GET /health` | none |

---

### 1. POST /api/v1/chat
Runs one agent turn (NLP → tool → LLM → persistence).
Request `ChatRequest`: `session_id` string 1–128 (client generated) · `message` string 1–1000, trimmed, not blank.
Response `ChatResponse`: `session_id`, `message_id`, `response`, `language` (fr|en|ar|tun_ar|tun_lat|unknown→never returned), `is_tunisian`, `intent`, `is_out_of_domain`, `destinations[]`, `processing_time_ms`, `tool_used`, `tool_success`, `llm_tokens_used`, `inquiry_status` (`"pending_approval"` when this turn recorded a flight/hotel request, else null).
Known issues: no auth or rate limit (token spend, DB growth, inquiry spam); no idempotency — a retried request can record a second inquiry; `session_id` is a bearer secret for the history endpoint; agent context is in process memory (breaks with >1 worker); 422 for blank/over-long message.

### 2. GET /api/v1/chat/{session_id}/history
Last 20 messages of the session's most recent conversation, oldest first; empty list for an unknown session.
Response `HistoryResponse`: `session_id`, `messages[]` {`id`, `role`, `content`, `intent`, `confidence`, `created_at`}.
Known issues: **unauthenticated read of any conversation if the id is known/guessable**; `session_id` has no pattern validation here (the voice token endpoint does validate `^[A-Za-z0-9_-]{1,128}$`).

### 3. GET /api/v1/analytics?days=7
Query: `days` 1–90 (default 7).
Response `AnalyticsResponse`: `period_days`, `generated_at`, `pending_approvals` (all time), `summary` {`total_conversations`, `total_messages`, `automation_rate`, `avg_messages_per_conversation`}, `conversations_by_day[]` {date (Tunisia local), count}, `language_distribution[]`, `intent_distribution[]`, `recent_inquiries[]` {id, inquiry_type, destination, raw_message (≤80 chars), created_at, status}, `recent_conversations[]` {session_id (first 8 chars), language, message_count, first_message (≤50), created_at}.
Known issues: fail-open key; hard-coded UTC+1; "automation rate" = share of conversations without an inquiry (not a resolution metric); several aggregate queries per call, no caching; no org scoping.

### 4. GET /api/v1/inquiries?status=&limit=20
Query: `status` (pending|handled|closed|pending_approval|approved|rejected, optional), `limit` 1–100.
Response `list[InquiryOut]`: `id`, `inquiry_type`, `status`, `destination`, `origin` (split from `"A → B"` for flights), `departure_date`, `return_date`, `travelers`, `budget`, `language`, `raw_message`, `customer_phone`, `customer_name`, `callback_time`, `agent_summary`, `agent_recommendation`, `approved_by`, `approved_at`, `approval_notes`, `created_at`.
Known issues: no pagination beyond `limit` (no offset/cursor); contains customer PII (name, phone) behind a shared key.

### 5. GET /api/v1/inquiries/pending-count
Response `{ "pending_approvals": int }` (counts `pending_approval` only; legacy `pending` rows are not counted though they are decidable).

### 6. PATCH /api/v1/inquiries/{id}/approve
Request `ApproveRequest`: `notes` ≤1000, `approved_by` ≤128 (free text), `customer_phone` ≤40 (validated/normalised to E.164, replaces the stored number).
Response `ApproveResponse` = `InquiryOut` + `whatsapp`: `sent | failed | no_phone | not_configured`.
Behaviour: row-locked (`SELECT … FOR UPDATE`), 404 unknown id, **409 if already decided** (only `pending_approval`/`pending` can be decided); commits the approval first, then sends WhatsApp (never raises).
Known issues: `approved_by` is not an identity; WhatsApp send is inline (a slow Twilio call holds the request up to 10 s) and unrecoverable on failure — no retry/outbox; can be re-armed via `/status` (see 8).

### 7. PATCH /api/v1/inquiries/{id}/reject
Request `RejectRequest`: `notes`, `approved_by`. Response `InquiryOut`. 404 / 409 as above.
Known issues: **the customer is never told** (no WhatsApp or any notification on rejection).

### 8. PATCH /api/v1/inquiries/{id}/status
Request `StatusUpdate`: `status` ∈ {pending, pending_approval, handled, closed}, `notes` ≤1000. Response `InquiryOut`.
Known issues: **no transition rules** — an approved/rejected inquiry can be reset to `pending_approval` and decided again (double WhatsApp); no `approved_by` recorded for who changed status; no audit trail.

### 9. POST /api/v1/voice/transcribe (multipart `file`)
Audio ≤10 MB (413), empty → 422, suffix whitelist `.wav .mp3 .webm .ogg .m4a` (else treated as wav); stored under `data/temp` with a random name and deleted in `finally`.
Response `{text, whisper_language}`. 503 if Whisper/ffmpeg missing, 422 if it cannot transcribe.
Known issues: open; CPU-bound (runs in a threadpool, one shared model); not installed on the lean Railway image.

### 10. POST /api/v1/voice/synthesize
Request `{text (≤500, not blank), language = "fr"}` → `audio/mpeg` bytes. 502 when gTTS fails.
Known issues: open proxy to Google TTS from our IP; gTTS unsuitable for commercial use.

### 11. GET /api/v1/voice/token?session_id=
`session_id` must match `^[A-Za-z0-9_-]{1,128}$`. Response `VoiceTokenResponse`: `token` (JWT), `url` (wss), `room` (= session_id), `identity` (`web-<12 hex>`), `expires_in` (≥60 s, default 600).
Grants: join that room only, publish microphone only, subscribe, no data. 503 when LiveKit is not configured (the web app then falls back to Web Speech), 429 when over 10 tokens/min/client IP.
Known issues: any caller can mint a token for any room id; limiter is per-process and keyed on `request.client.host` (shared IP behind a proxy); each token can start a billable agent job.

### 12. GET /api/v1/voice/health
`{ "whisper": "ready|downloading|unavailable|ffmpeg_missing", "tts": "ready|unavailable" }` without loading models.

### 13. GET /health
Always 200. `{status: "ok"|"degraded", db: "connected"|"unreachable", app, version, env}`. Because it never fails, a Railway health check cannot detect a dead database.

---

---

## Phase 3: workflows (`/api/v1/organizations/{org_id}/workflows`)

Same rules as the other organization routes: the caller must be an active member of `{org_id}` (403 otherwise); an id of another
organization is a 404. Operators and above read and decide; admins and owners create definitions.

| Method | Path | Role | What |
|---|---|---|---|
| POST | `/definitions` | admin | Body `{name, description?, trigger_type, definition, status?}`. `trigger_type`: `inquiry_created`, `inquiry_approved`, `manual`, `conversation_ended`, `webhook`. `status`: `active` (default) or `draft` (saved, never triggered). The graph is validated by `workflow_validator.validate_workflow_dag` (Phase 6): a broken one is a **422 whose `detail` is the list of every problem**, one sentence each. The same name again is the next version. 201 |
| GET | `/definitions` | operator | The organization's definitions, newest first |
| GET | `/definitions/{id}` | operator | One definition (404 for another organization's) |
| PUT | `/definitions/{id}` | admin | Body `{name, description?, trigger_type, definition}` (validated like a new one). A **draft** is changed in place; an `active` or `archived` workflow is never edited under its runs: the save makes a **new draft version** (same name, next number) and the response carries its new id |
| POST | `/definitions/{id}/publish` | admin | Validates the stored graph again, makes it `active` and archives the other active versions of the same name. Publishing an active workflow changes nothing. 422 with the list when the graph is broken |
| GET | `/executions?status=&limit=50&offset=0` | operator | Executions with `current_node_id` and `step_count`. `status`: running, waiting_human, completed, failed, cancelled (422 otherwise); `limit` 1-200 |
| GET | `/executions/{id}` | operator | The run: `steps` (node, type, status, output, `duration_ms`), `approvals`, `context`, and `pending_approval` (with the inquiry) while it waits |
| GET | `/approvals/pending` | operator | Approvals waiting for a person, oldest first, each with its `inquiry` (type, destination, dates, travelers, name, phone, best time to call, agent summary) |
| POST | `/approvals/{id}/decide` | operator | Body `{decision: "approved" \| "rejected", notes?}`. Records the decision, moves the inquiry, continues the workflow along the matching branch, and (when approved) starts the organization's `inquiry_approved` workflow. 404 for an approval of another organization, 409 when already decided |

**Definition JSON.** Either a list of nodes (`{"nodes": [{"id", "type", "next", ...}]}`) or the keyed shape
(`{"start_node": "start", "nodes": {"start": {"type": "trigger", "next_node": "check_vip"}, ...}}`); the schema is documented in
`app/services/workflow_graph.py`. Node types: `trigger`, `condition` (`condition_expr`: `path op literal`, ops `== != > >= < <= in, not in, contains`; parsed, never evaluated),
`action` (`action_type`: `send_whatsapp`, `update_inquiry_status`, `create_task`, `http_webhook`), `human_approval` (`timeout_seconds`, `next_node`, `reject_node`), `delay` (`delay_seconds`), `end`.

**Existing endpoints that changed.** `PATCH /api/v1/inquiries/{id}/approve|reject`: when the inquiry's workflow is waiting for a human, the
decision goes through the workflow (same response; `whatsapp` reports what the workflow's notification step did). An inquiry without a
workflow behaves exactly as before. Approving also starts the organization's `inquiry_approved` workflow, if it has one.

## Phase 4: the inbox (`/api/v1/organizations/{org_id}/...`)

Same rules as the other organization routes: the caller must be an active member of `{org_id}` (403 otherwise); an id of another organization is a 404. **Every route needs an operator or above** (a viewer reads and does nothing here); creating, changing and managing teams needs an admin or owner. Ids are UUIDs.

An *inbox conversation* is a case an agent works on. It is **not** the AI chat thread (`conversations`/`messages`, which the assistant's memory and the customer's history read): it is created when an inquiry is recorded, and mirrors that chat so the agent sees the whole exchange, plus what only the agency sees (internal notes, system events).

| Method | Path | What |
|---|---|---|
| GET | `/conversations?status=&priority=&assigned_to_user_id=&assigned_to_team_id=&channel=&search=&page=&page_size=` | Most recently active first. **Only `open` unless `status` says otherwise** (`open`, `assigned`, `pending`, `resolved`, `closed`, or `all`). `search` matches name, phone, e-mail, subject (wildcards are literal). `page_size` 1-100. Each item has the assignee's name and a `last_message` preview |
| GET | `/conversations/{id}` | The whole thread (`messages` with `sender_type`, `sender_name`, `is_internal`), and the inquiry summary. This is the **agents'** view: internal notes and system events are in it |
| POST | `/conversations/{id}/messages` | `{content, is_internal?}` → 201. The sender is always the signed-in agent. `is_internal: true` is a note for the other agents. The message is stored; it is **not sent to the customer yet** (no channel is connected) |
| POST | `/conversations/{id}/assign` | `{user_id?, team_id?}` (at least one; the user must be an active member, the team active and of this organization). Status becomes `assigned`; a system line says who got it. 409 on a resolved conversation |
| POST | `/conversations/{id}/takeover` | The caller takes the case: assigned to them, status `assigned`, and its **inquiry is marked `handled`**. A workflow of that inquiry that was waiting for an approval is **cancelled** |
| POST | `/conversations/{id}/resume-ai` | Operator or above. Gives the conversation back to the assistant (`ai_paused: false`) and adds the system line "L'assistant IA a repris." Takeover sets `ai_paused: true`; while paused, chat answers a fixed fr/en/ar message without NLP or LLM |
| POST | `/conversations/{id}/resolve` | Status `resolved`, `resolved_at` set, a system line. 409 when already resolved or closed. A new customer message in the chat reopens it |
| PATCH | `/conversations/{id}/priority` | `{priority: low \| normal \| high \| urgent}` |
| PATCH | `/conversations/{id}/tags` | `{tags: [...]}` replaces them (trimmed, de-duplicated without regard to case; at most 20 of 40 characters) |
| GET | `/assignees` | The organization's active users `{id, full_name, email, role}`: what the assign and task pickers list |
| GET | `/customers/{phone_or_email}/timeline` | Every conversation of one customer (a phone in any format, or an e-mail), latest first, each with its inquiry summary and `message_count`. **An unknown customer is `[]`, not a 404.** URL-encode a `+` as `%2B` |
| GET | `/teams` | Active teams with their members (`?include_inactive=true` for all) |
| POST | `/teams` | admin · `{name, description?, color?}` (`#rrggbb`) → 201; 409 when the name exists |
| PATCH | `/teams/{id}` | admin · `{name?, description?, color?, is_active?}` |
| POST | `/teams/{id}/members` | admin · `{user_id}` → 201 with the team; 422 for someone who is not a member of the organization, 409 when already in |
| DELETE | `/teams/{id}/members/{user_id}` | admin · 204 |
| GET | `/tasks?status=&assigned_to_user_id=&conversation_id=&due_before=&page=&page_size=` | Due soonest first (no due date last) |
| POST | `/tasks` | `{title, description?, priority?, assigned_to_user_id?, conversation_id?, inquiry_id?, due_at?}` → 201 |
| PATCH | `/tasks/{id}` | Only the fields sent change (an explicit `null` clears the assignee or the due date). Moving to `done` stamps `completed_at`; moving back clears it |
| POST | `/tasks/{id}/complete` | → `done`. 409 when already done or cancelled |

**How things get into the inbox.** Recording an inquiry (the agent's flight request, or the hotel the customer picked) opens its inbox conversation in a savepoint (a failure never costs the customer's request) and copies the chat so far; every later chat turn of that session is mirrored too. A workflow's `create_task` step becomes a real task (`source: "workflow"`, tied to the inquiry and its conversation) when the outbox processor delivers its `task_created` event.

**Never customer-facing.** `is_internal` notes and `system` events are for agents only. No customer-facing route reads the inbox yet; any future one must go through `conversation_service.customer_visible` (tested).

## Next.js proxy routes (`web/app/api/*`)
Browser → Next (checks header `x-dashboard-password` with `timingSafeEqual`, fails closed when `DASHBOARD_PASSWORD` unset) → FastAPI with `X-API-Key`. A 401 from FastAPI is rewritten to 502 (server key problem, not the user's).

| Route | Forwards to |
|---|---|
| `GET /api/analytics?days=` | `GET /api/v1/analytics` |
| `GET /api/inquiries?status=&limit=` | `GET /api/v1/inquiries` |
| `GET /api/inquiries/pending-count` | `GET /api/v1/inquiries/pending-count` |
| `PATCH /api/inquiries/{uuid}/{approve\|reject\|status}` | matching PATCH (uuid and action whitelisted) |

## Cross-cutting issues
- No API versioning policy beyond the `/api/v1` prefix; chat is mounted by its own router prefix, the others via `include_router(prefix="/api/v1")`.
- No request-id / correlation id, no structured error codes, no pagination envelope, no rate limiting except the voice token.
- CORS wildcard methods/headers; the Vercel regex accepts every `*.vercel.app`.


## Industry packs (public, no token)
| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/industry-packs` | `[{name, display_name, description, tools, effective_tools, default_language, inquiry_types}]` for `hospitality` and `healthcare` |
| GET | `/api/v1/industry-packs/{name}` | The same plus `tool_details` (name, description). 404 for an unknown pack. The pack's prompt text is not exposed |

Agent versions (`POST .../agents/{id}/versions`) accept `industry_pack` (null, blank = none; unknown name = 422). Version responses include `industry_pack` and `effective_tools` (the version's own tools plus the pack's). Conversation responses include `ai_paused`.


## Phase 6: usage, plans and SLA (`/api/v1/organizations/{org_id}/...`)

| Method | Path | Role | What |
|---|---|---|---|
| GET | `/usage?year=&month=` | operator | The month's usage against the organization's plan (default: the current UTC month). `{plan, period: "2026-11", usage: {llm_tokens_input, llm_tokens_output, api_call, whatsapp_message, workflow_execution: {used, limit, pct}}, resources: {agents, knowledge_bases, team_members: {used, limit, pct}}}`. `limit` -1 = unlimited. Limits are **enforced** since Phase 7 (see below). 422 for a month outside 1-12 |
| GET | `/usage/events?event_type=&limit=100&offset=0` | **admin** | The usage log, newest first (`limit` 1-500), `{items, total, limit, offset}`. For debugging; operators get 403 |
| GET | `/sla/overdue?limit=50` | operator | `{count, conversations: [...]}`: open, assigned and pending conversations whose `sla_due_at` has passed, most overdue first (`count` is the total, `conversations` is cut at `limit`) |

`sla_due_at` is set when a conversation is created and again whenever its priority changes (`PATCH /conversations/{id}/priority`): urgent 1 h, high 2 h, normal 8 h, low 24 h, counted from that moment.

Plans (`BillingService.PLAN_LIMITS`): `free` (default for a new organization), `starter`, `pro`. A plan name the table does not know counts as `free`.


## Phase 7: billing enforcement, clinic details, live events (`/api/v1/organizations/{org_id}/...`)

### Hard billing
At a plan's limit, the work is refused **before** it happens, and nothing in the refusal says how much was used.

| Where | What happens at the limit |
|---|---|
| `POST /api/v1/chat` (`api_call`) | **429** with `detail: {"error": "usage_limit_exceeded", "event_type": "api_call", "plan": "free", "message": "Limite mensuelle atteinte. Mettez à niveau votre plan pour continuer.", "upgrade_url": "/dashboard/billing"}`. No NLP, tool or model work is done, and a refused call is not counted |
| Outbox WhatsApp message (`whatsapp_message`) | not sent; the event is marked `failed` with `last_error = "usage_limit_exceeded"` at once (no retries); other events carry on |
| Workflow trigger (`workflow_execution`) | `WorkflowLimitError("Workflow limit exceeded: limit exceeded for workflow_execution")` before the run exists; the callers (a recorded inquiry, an approval) keep going without the workflow and log a warning |

If the billing check itself fails (database trouble) the work is let through and a warning is logged. The voice agent talks to the orchestrator directly and is only checked softly (a warning).

| Method | Path | Role | What |
|---|---|---|---|
| GET | `/billing` | operator | `{plan, limits, usage, upgrade_available, upgrade_to, upgrade_url, plans}`: the plan and its limits (-1 = unlimited), this month's usage per metered kind, the next plan up (`free` → `starter` → `pro`; `null` at the top), a dashboard path, and the limits of every plan |

### Clinic details (per organization)
| Method | Path | Role | What |
|---|---|---|---|
| GET | `/clinic-config` | operator | `{clinic_name, clinic_address, clinic_phone, clinic_hours, clinic_specialties}`; `null` for a field that is not set |
| PATCH | `/clinic-config` | **admin** | Partial update: only the fields in the body change; `null` or blank clears one (stored as NULL, never as an empty string); an unknown field is a 422; lengths 120 / 300 / 40 / 200 / 500. Audited by field name |

The healthcare assistant uses, for each field: the organization's value, else the `CLINIC_*` environment variable, else "Non configuré".

### Live events (Server-Sent Events)
| Method | Path | Role | What |
|---|---|---|---|
| GET | `/events/stream` | operator | `text/event-stream`. Token in the `Authorization` header, else in `?token=` (a browser `EventSource` cannot send headers): the same access token, checked the same way (a refresh token or an expired one is 401; a non-member or a viewer is 403). A `: connected` comment first, a `: keepalive` comment every 15 s, and one `data: {"type": ..., "data": {...}}` block per event. 429 when the organization already holds 50 streams open |

Events (all carry `conversation_id`): `conversation.created` (`channel`, `customer_name`, `status`), `message.received` (`message_id`, `sender_type`, `is_internal`, `content_preview` = first 80 characters), `conversation.assigned` (`assigned_to_user_id`, `assigned_to_team_id`), `conversation.resolved`, `conversation.taken_over` (`assigned_to_user_id`). Events go to the organization's own subscribers only. The bus is **in-process**: one API instance.

The dashboard does not use `?token=`: its session is an httpOnly cookie, so the browser opens `GET /api/events/{org_id}` on the Next app, which opens this stream with the token on the server.
