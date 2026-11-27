# Rihla — Project Status

**As of:** 2026-11-27 · **Phase:** 0 (audit) complete → entering **Phase 0.5 (repo hygiene)**, then Phase 1 (auth + multi-tenancy)
**Branch / HEAD:** `master` @ `7980247` "feat: LiveKit voice agent + TripAdvisor hotel search" (2 commits total) · **working tree:** 25 modified, 7 untracked files (uncommitted work)

## Tests
`pytest tests/ -v --tb=short` (Python 3.10.11, pytest 9.2, real local PostgreSQL, rolled-back transactions):

**854 collected → 853 passed · 0 failed · 1 skipped · 235.8 s**
- Skipped: 1 test marked `live_amadeus` (needs real Amadeus keys; the conftest deliberately blanks them).
- Handoff claimed 682; the extra 172 tests come from uncommitted work (contact collection 67, unknown-city hotels 68, voice-token 25, …).
- Gaps: no auth tests (no auth), no migration tests, no frontend tests, no NLP accuracy gate, no live external-API checks.
- Full console output: `pytest_out.txt` in the session scratchpad (`C:\Users\AHMEDD~1\AppData\Local\Temp\claude\3a33ff42d3f50757\c020cd79-10a5-4d18-b850-4f5af56f688f\scratchpad\pytest_out.txt`).

## What exists and works
Multilingual chat (fr/en/ar/Tunisian Arabic + Latin) with ML NLP pipeline; weather, exchange, destination info, FAQ; hotel search (TripAdvisor) with offer selection and contact collection (name, phone, callback time); flight/hotel **inquiry capture with human approval** and WhatsApp confirmation (Twilio sandbox); analytics dashboard; Next.js web app; LiveKit real-time voice agent (Whisper STT, Cartesia/gTTS TTS); Railway deploy files.

## Known bugs / defects (from the audit)
| Sev | Item |
|---|---|
| **Critical** | `app/database/models/` is git-ignored (pattern `models/`) → not in the repository; clean clone/CI/Railway cannot import the models |
| High | No authentication on chat/history/voice; agency key fails open when `ANALYTICS_API_KEY` is empty |
| High | `PATCH /inquiries/{id}/status` can reset an approved/rejected inquiry to `pending_approval` → double decision / double WhatsApp |
| High | No idempotency on inquiry creation (voice preemption is disabled, but retries still duplicate) |
| Med | Rejected inquiries send no customer notification |
| Med | Agent session state is in memory (lost on restart, wrong with >1 worker) |
| Med | Railway lean image runs the mock keyword NLP; Whisper is absent from `requirements.txt` (voice transcribe → 503) |
| Med | `/health` always 200 (cannot detect a dead DB); `LOG_JSON` setting unused |
| Med | Amadeus flight search targets `test.api.amadeus.com`; live status unverified; hotels rely on a scraper API |
| Low | Dockerfile Python 3.11 vs runtime.txt 3.10.11; dead config (`gemini_*`, `llm_max_tool_iterations`); unused `feedback` table; legacy Streamlit app; `approved_by` free text |

## Decisions pending
Python version · own JWT auth vs managed IdP · session-state store · RLS yes/no · commercial TTS/STT provider · licensed flight/hotel supply.

## Next actions (in order)
1. Fix `.gitignore` (`models/` → `/data/models/`), commit the working tree in logical commits, create a remote, push. *(Q0, Q4, Q2 — ~2 h)*
2. Add CI: pytest, ruff, mypy, `alembic upgrade head` on an empty DB, `alembic check`, web lint/build.
3. Quick wins Q5–Q8: mandatory API key in production, status-transition rules, rate limits, `/ready`.
4. Rejection WhatsApp notice (Q3) and a demo-grade `AGENT_INDUSTRY` switch (Q1).
5. Rotate any API key that has ever been shared in chat; confirm `.env` is not tracked (verified: it is ignored).
6. Start Phase 1 with the migrations in DATABASE_DESIGN.md §4–6.

## Documents
`CURRENT_STATE_AUDIT.md` · `TARGET_ARCHITECTURE.md` · `DATABASE_DESIGN.md` · `API_REFERENCE.md` · `TECHNICAL_DECISIONS.md` · `IMPLEMENTATION_ROADMAP.md` (risks + quick wins) · this file.

## Audit rules followed
No application code changed, no feature added, no migration run. The only files written are the seven documents above (plus the pytest log in the scratchpad).
