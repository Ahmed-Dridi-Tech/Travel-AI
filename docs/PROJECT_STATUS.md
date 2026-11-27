# Rihla — Project Status

**As of:** 2026-11-28 · **Phase:** 1 (authentication, organizations, multi-tenancy) complete → next: remote + CI, then Phase 2 (AI workforce)
**Branch:** `master` · working tree clean · Phase 1 = 10 commits (`git log --oneline`)

## Tests
`pytest tests/` (Python 3.10.11, real local PostgreSQL, rolled-back transactions): **968 collected → 967 passed · 0 failed · 1 skipped** (the `live_amadeus` test, which needs real keys) · 248 s.
- Baseline before Phase 1: 878. Phase 1 added **90**: `test_auth.py` 30 (passwords, JWT, API keys, settings), `test_auth_api.py` 27 (register/login/refresh/me/organizations/API keys), `test_tenant_isolation.py` 26 (two organizations, API keys, roles, legacy key, production mode, voice rooms), `test_seed_org.py` 7.
- No credential is written in any new test: e-mails, passwords, keys and organization names are random per run; the JWT signing key is generated in `tests/conftest.py`.
- Gaps: no frontend tests (the sign-in flow was checked by hand against a running API and Next server), no load test, no real LiveKit/Whisper checks.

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

## Known issues / follow-ups
| Sev | Item |
|---|---|
| Med | Logout is stateless and refresh tokens cannot be revoked server-side (needs the `refresh_tokens` table from DATABASE_DESIGN.md) |
| Med | Voice calls through the HTTP brain (LiveKit Cloud image) are recorded under the demo organization: that brain has no per-organization API key yet. The local brain is organization-aware (rooms are `<org id>__<session id>`) |
| Med | `demo@rihla.ai` and its password are public (they are in `scripts/create_demo_user.py`); the script refuses `APP_ENV=production` without `--allow-production` |
| Med | `SECRET_KEY` is random per process when unset in development: sessions end on every restart. Production refuses to boot without 32 or more characters |
| Med | Rejected inquiries still send no customer notification; `/health` always 200; Amadeus flights unverified; lean Railway image runs the mock NLP |
| Low | In-memory agent state and rate limiters (one process); no e-mail verification or password reset; invitations and member management are not built (only listing); no org switcher on the chat page |

## Next actions (in order)
1. Create a remote and push (none exists); add CI: pytest, `alembic upgrade head` on an empty DB, `alembic check`, web lint/build.
2. Set `SECRET_KEY` (32 or more characters) and `ALLOW_UNAUTHENTICATED_CHAT=false` for any public deployment; run `python scripts/create_demo_user.py` only on demo databases.
3. Quick wins still open: rejection WhatsApp notice, a `/ready` that fails without the database, rate limits on `/chat` and the voice endpoints.
4. Phase 2: agent configuration and versions, knowledge base, tool registry; a per-organization API key for the HTTP voice brain.

## Documents
`CURRENT_STATE_AUDIT.md` (Phase 0 findings: several are now fixed, see above) · `TARGET_ARCHITECTURE.md` · `DATABASE_DESIGN.md` · `API_REFERENCE.md` · `TECHNICAL_DECISIONS.md` · `IMPLEMENTATION_ROADMAP.md` · this file.

## What exists and works
Multilingual chat (fr/en/ar/Tunisian Arabic + Latin) with ML NLP pipeline; weather, exchange, destination info, FAQ; hotel search (TripAdvisor) with offer selection and contact collection (name, phone, callback time); flight/hotel **inquiry capture with human approval** and WhatsApp confirmation (Twilio sandbox); analytics dashboard; Next.js web app; LiveKit real-time voice agent (Whisper STT, Cartesia/gTTS TTS); Railway deploy files.
