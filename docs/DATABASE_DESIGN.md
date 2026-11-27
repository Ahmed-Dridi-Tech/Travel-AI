# Rihla — Database Design

> **Phase 1 status (2026-11-28).** Implemented by migration `a1d7c3e5b9f2` (chain: `734a4371c439`, `254da7f306a6`, `30add03c8b0e`, `8c1f5a2d9b47`, `a1d7c3e5b9f2`): tables `organizations`, `users`, `memberships`, `api_keys`, `audit_logs` (columns as in the Phase 1 brief; `users.email` is lower-case and unique; `api_keys.key_hash` is a SHA-256 and unique; `audit_logs` is indexed on `(organization_id, created_at)` and `(action, created_at)`), and `org_id uuid NOT NULL REFERENCES organizations(id)` plus an index on `conversations`, `inquiries`, `destinations` and `feedback` (backfilled to the Demo Agency organization `00000000-0000-0000-0000-000000000001`). `destinations` is unique on `(org_id, slug)`; the demo organization's destinations are the shared catalogue every organization sees. `messages` has no `org_id` (it inherits through its conversation). **Not built:** `roles`/`permissions`/`role_permissions` (a role is a string on the membership), `refresh_tokens`, `customers`. `session_id` is still non-unique (behaviour unchanged, as instructed); conversations are looked up by `(org_id, session_id)`.

> **Phase 2 status (2026-11-28).** Migration `b2e8d4f6a1c3` adds `agents` (index on `(organization_id, status)`), `agent_versions` (unique `(agent_id, version_number)`; `knowledge_base_ids` is a JSONB list of ids), `knowledge_bases`, `knowledge_documents`, `knowledge_chunks` (+ `is_active`; the attribute for the `metadata` column is `chunk_metadata`; `embedding` is `vector(768)` with an ivfflat cosine index when pgvector can be created, `REAL[]` otherwise: **this database uses `REAL[]`**) and seeds the demo organization's published Rihla v1 (agent id `...00a1`, version id `...00b1`). Alembic ignores the `embedding` column type and the ivfflat index in autogenerate (`alembic/env.py`). Downgrade drops the five tables and leaves the `vector` extension. Raw files live under `data/uploads/<org>/<document>/` (git-ignored).


Source of truth: `app/database/models/*.py` (read from disk — **note: not in git, see CURRENT_STATE_AUDIT §0.2**) and `alembic/versions/*.py`. PostgreSQL 16, SQLAlchemy 2 async, psycopg 3. All PKs are UUID (client-side `uuid4`). Timestamps are `timestamptz`. Constraint names follow `NAMING_CONVENTION` (`pk_`, `fk_`, `ix_`, `uq_`, `ck_`).

## 1. Existing tables

### conversations
| Column | Type | Null | Notes |
|---|---|---|---|
| id | uuid | no | PK |
| session_id | varchar(128) | no | client-generated; **indexed, not unique** |
| language | varchar(16) | no | fr · en · ar · tun_ar · tun_lat |
| created_at | timestamptz | no | default `now()` |
| updated_at | timestamptz | no | default `now()`, `onupdate` |

Relations: 1→N messages, 1→N inquiries (both `ON DELETE CASCADE`).

### messages
| Column | Type | Null | Notes |
|---|---|---|---|
| id | uuid | no | PK |
| conversation_id | uuid | no | FK conversations.id CASCADE, indexed |
| role | enum `message_role` (user, assistant) | no | |
| content | text | no | |
| intent | varchar(64) | yes | NLP intent of the turn |
| confidence | float | yes | |
| created_at | timestamptz | no | strictly increasing within the process |

### inquiries
| Column | Type | Null | Notes |
|---|---|---|---|
| id | uuid | no | PK; first 8 hex chars (upper-case) = the customer-facing reference |
| conversation_id | uuid | no | FK CASCADE, indexed |
| inquiry_type | enum `inquiry_type` (flight, hotel, package, other) | no | |
| destination | varchar(128) | yes | flights: `"Origin → Destination"` (string-encoded) |
| departure_date / return_date | date | yes | |
| travelers | int | yes | CHECK `travelers IS NULL OR travelers > 0` |
| budget | varchar(64) | yes | free text |
| language | varchar(16) | no | |
| status | enum `inquiry_status` (pending, handled, closed, pending_approval, approved, rejected) | no | default `'pending'`, indexed |
| raw_message | text | no | |
| customer_phone | varchar(32) | yes | E.164 (migration 30add03c8b0e) |
| customer_name | varchar(128) | yes | (migration 8c1f5a2d9b47) |
| callback_time | varchar(128) | yes | free text (8c1f5a2d9b47) |
| agent_summary | text | yes | (254da7f306a6) |
| agent_recommendation | varchar(255) | yes | e.g. "TU752 · 850 TND" |
| approved_by | varchar(128) | yes | free text typed in the dashboard |
| approved_at | timestamptz | yes | |
| approval_notes | text | yes | |
| created_at / updated_at | timestamptz | no | |

### destinations
id uuid PK · slug varchar(64) **unique** · name_fr/name_ar/name_en varchar(128) · region varchar(64) · description_fr/description_en text · tags text[] · best_months int[] (CHECK `best_months <@ ARRAY[1..12]`) · avg_budget_tnd int · active bool (default true) · created_at.
Seeded by `scripts/seed_destinations.py` from `data/destinations.json` (162 lines). The gazetteer used by NLP is a separate file (`data/destinations_gazetteer.json`) — **two sources of truth**.

### feedback
id uuid PK · message_id uuid FK messages.id CASCADE (indexed) · rating int CHECK in (1, -1) · created_at. **No code path writes or reads it.**

### Alembic bookkeeping
`alembic_version` (managed).

## 2. Migrations in order

| # | Revision | Date | What | Reversible |
|---|---|---|---|---|
| 1 | `734a4371c439` initial_schema | 2026-10-31 | conversations, destinations, inquiries, messages, feedback + 3 enums + indexes | yes (drops enums) |
| 2 | `254da7f306a6` inquiry_approval_workflow | 2026-11-14 | `ALTER TYPE inquiry_status ADD VALUE` ×3 (in `autocommit_block`), 5 approval columns | yes, **rebuilds the enum** and resets decided rows to `pending` (data loss of decisions) |
| 3 | `30add03c8b0e` inquiry_customer_phone | 2026-11-14 | `inquiries.customer_phone` | yes |
| 4 | `8c1f5a2d9b47` inquiry_contact_details | 2026-11-23 | `customer_name`, `callback_time` | yes — **file is untracked in git** |

Chain is linear (no branches). Revision 1 was autogenerated; 4 was hand-written (its id is not an Alembic hash). Not run by this audit.

## 3. Multi-tenancy additions (target)

Every tenant-owned table gets `org_id uuid NOT NULL REFERENCES organizations(id)`.

| Table | Change | Notes |
|---|---|---|
| conversations | add `org_id`; add `customer_id` (nullable) later; make `UNIQUE (org_id, session_id)` | session_id stops being globally meaningful |
| messages | add `org_id` (denormalised from conversation) | lets RLS and analytics filter without a join; backfilled from the parent |
| inquiries | add `org_id`, later `customer_id`, `assigned_to` | |
| feedback | add `org_id` | or drop the table until used |
| destinations | add `org_id` **nullable**: `NULL` = shared global catalogue, non-NULL = tenant override | `slug` unique → `UNIQUE (org_id, slug)` plus partial unique index for NULL |
| (new) every Phase 2+ table | `org_id` from day one | |

Indexes: `(org_id, created_at DESC)` on conversations and inquiries; `(org_id, status, created_at DESC)` on inquiries; `(org_id, conversation_id, created_at)` on messages.
Isolation in depth: (1) a request-scoped `OrgContext` dependency, (2) a repository base class that **always** applies `org_id`, (3) optional PostgreSQL RLS (`SET LOCAL app.org_id`) as a safety net, (4) a test that creates two orgs and asserts no cross-read on every endpoint.

## 4. New tables for Phase 1

```
organizations   id uuid PK, name text, slug text UNIQUE, status text (active|suspended),
                plan text, timezone text default 'Africa/Tunis', default_language text,
                settings jsonb default '{}', created_at, updated_at

users           id uuid PK, email citext UNIQUE, password_hash text (argon2id), full_name text,
                is_active bool, email_verified_at, last_login_at, created_at, updated_at

memberships     id uuid PK, org_id FK, user_id FK, role_id FK, status (active|invited|disabled),
                invited_by FK users, created_at,  UNIQUE (org_id, user_id)

roles           id uuid PK, org_id FK NULL (NULL = system role), key text (owner|admin|operator|viewer),
                name text, is_system bool,  UNIQUE (org_id, key)

permissions     id uuid PK, key text UNIQUE (e.g. inquiries:read, inquiries:approve, analytics:read, members:manage), description

role_permissions role_id FK, permission_id FK, PRIMARY KEY (role_id, permission_id)

refresh_tokens  id uuid PK, user_id FK, family_id uuid, token_hash text, expires_at, revoked_at,
                replaced_by uuid, user_agent text, ip inet, created_at     -- needed for refresh + logout + reuse detection

api_keys        id uuid PK, org_id FK, name text, key_prefix text (shown), key_hash text (sha-256 of the secret),
                scopes text[], created_by FK users, last_used_at, expires_at, revoked_at, created_at

audit_logs      id uuid PK, org_id FK NULL, actor_type (user|api_key|system|agent), actor_id uuid NULL,
                action text, resource_type text, resource_id text, before jsonb, after jsonb,
                ip inet, user_agent text, request_id text, created_at   -- append-only, INSERT-only grants
```
Seed: 4 system roles × a permission matrix (owner = all; admin = all but billing/ownership transfer; operator = read + decide inquiries; viewer = read).

## 5. Migration risks

| Table / change | Risk | Why |
|---|---|---|
| Add nullable `org_id` columns | **Low** | additive, metadata-only in PG 16 |
| Backfill `org_id` with the default org | Low–Med | small tables today; batch it if rows grow |
| `SET NOT NULL` | Med | takes a lock/scan: add a `CHECK (org_id IS NOT NULL) NOT VALID`, `VALIDATE`, then `SET NOT NULL` |
| `session_id` uniqueness per org | **Med** | current data may contain duplicate `session_id`s (non-unique index, "latest wins") → dedupe first |
| `destinations.slug` unique change | Med | replaces the unique index; two-step swap |
| `inquiry_status` enum | Med | `ADD VALUE` cannot run inside a transaction with its first use (already handled by `autocommit_block`); downgrade of rev 2 is destructive — never downgrade past it in production |
| Models excluded from git | **High (process)** | until `.gitignore` is fixed and the models committed, the migration chain cannot be reproduced from the repo |
| `agent_summary` etc. are free text | Low | no change needed |
| Hard FK from `inquiries.approved_by` text → users | Med | keep the text column; add `approved_by_user_id` nullable, never rewrite history |

## 6. Strategy: additive, never destructive

1. **Expand** — new tables + nullable columns + new indexes (`CREATE INDEX CONCURRENTLY`). Deployable while the old code runs.
2. **Backfill** — insert one `Default Organization`, set `org_id` on all rows (idempotent script, batched).
3. **Dual-run** — code writes `org_id` on every insert; reads still tolerate NULL.
4. **Enforce** — `NOT VALID` check → `VALIDATE` → `SET NOT NULL`; enable RLS in log-only/permissive mode first.
5. **Contract** (later, separate release) — drop `approved_by` free text usage, `feedback` if still unused, the old unique indexes.
Rules: one concern per migration; every migration has a tested downgrade *or* is explicitly marked irreversible; add a CI job that runs `alembic upgrade head` on an empty DB, then `downgrade -1 / upgrade head` for the newest revision, then `alembic check` for model/migration drift; never autogenerate without reading the output (enum values are not detected).
