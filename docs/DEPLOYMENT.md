# Deployment Guide

Backend (FastAPI + PostgreSQL) on **Railway**, dashboard (Next.js) on **Vercel**. Nothing in this repository deploys anything by itself:
these are the files and the steps for when you decide to.

## What is in the repository

| File | Purpose |
|---|---|
| `Dockerfile` | The API image (Python 3.10.11, `requirements.txt`). Runs `alembic upgrade head`, then `uvicorn` on `$PORT` (8000 by default) |
| `railway.toml` | Tells Railway to build that Dockerfile, the start command, the `/health` check (30 s) and the restart policy (on failure, 3 times) |
| `.dockerignore` | Keeps `.env*`, tests, docs, `web/` and the ML models out of the image |
| `Procfile`, `runtime.txt` | Older Nixpacks files; ignored while `railway.toml` selects the Dockerfile |

`GET /health` answers `200` with `{"status": "ok", "db": "connected", "version": ...}` (`"degraded"` when the database cannot be reached).

## Railway (backend + PostgreSQL)

1. Create a Railway project and add the **PostgreSQL** plugin.
2. Add a service from the GitHub repo (it reads `railway.toml`). Railway redeploys on every push to `main`.
3. Set the variables below on the API service. `DATABASE_URL` is provided by the plugin (Railway hands out `postgresql://…`; the app rewrites it for its driver).
4. After the first deploy, create the first account (see "First user").

### Required in production

| Variable | Value |
|---|---|
| `DATABASE_URL` | set by the PostgreSQL plugin (reference it: `${{Postgres.DATABASE_URL}}`) |
| `SECRET_KEY` | at least 32 characters, or the app refuses to boot: `openssl rand -hex 32` |
| `APP_ENV` | `production` |
| `CORS_ORIGINS` | comma-separated origins of the dashboard, e.g. `https://your-app.vercel.app` (any `https://*.vercel.app` is also allowed by `CORS_ORIGIN_REGEX`) |
| `LLM_PROVIDER` | `anthropic` (the default `mock` answers with canned text) |
| `ANTHROPIC_API_KEY` | your key (never commit it; never print it) |
| `USE_MOCK_NLP` | `true`: the image has no ML stack (no torch / spaCy / fastText / models). The mock NLP is much weaker than the real pipeline: decide this on purpose |
| `ALLOW_UNAUTHENTICATED_CHAT` | `false` for a real deployment. When `true` the public chat belongs to the demo organization, **and its usage counts against that organization's plan**: anyone can use up its monthly calls and the chat then answers 429 |
| `WHATSAPP_PROVIDER` | `log` (nothing is sent) until `twilio` or `buzzbip` is set up |
| `ANALYTICS_API_KEY` | `openssl rand -hex 16`: when set, the legacy shared key is required on the analytics endpoint |

### Optional

`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` (browser voice call) · `RAPIDAPI_KEY` (hotel search) · `OPENWEATHER_API_KEY` · `EXCHANGE_RATE_API_KEY` ·
`AMADEUS_API_KEY`, `AMADEUS_API_SECRET` · `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM` · `BUZZBIP_API_KEY`, `BUZZBIP_API_URL` ·
`CALENDAR_PROVIDER` (`log`; Google is not built yet) · `OUTBOX_ENABLED` (`true`: the outbox processor runs inside the API process).

The healthcare assistant's clinic details are **per organization** now (Dashboard → Paramètres → Clinique). `CLINIC_NAME`, `CLINIC_ADDRESS`,
`CLINIC_PHONE`, `CLINIC_HOURS`, `CLINIC_SPECIALTIES` remain as a deployment-wide fallback for any field an organization has not set.

### One instance only

The real-time push (`/events/stream`) and the outbox processor run inside the API process. Run **one** replica: with two, a dashboard connected
to one instance does not see events produced on the other (Phase 8 moves this to Redis).

### First user

`scripts/create_demo_user.py` makes the demo owner (`demo@rihla.ai`). Its default password is public (it is in the script), and the script refuses
`APP_ENV=production` unless you pass `--allow-production`. For a real deployment give your own: 

```
python scripts/create_demo_user.py --email you@example.com --password "<a strong one>" --allow-production
```

`railway run` runs the command on your machine with the service's variables: Railway's internal database host is not reachable from there, so
point it at the plugin's **public** connection string (`DATABASE_PUBLIC_URL`) for that one command, or run it from the service's own shell.

### Plans

A new organization is on the `free` plan; limits are enforced (chat 429, WhatsApp not sent, workflows not started). The demo organization and any organization
created before Phase 6 are on `starter`. To change one: `UPDATE organizations SET plan = 'pro' WHERE id = '…';` (there is no payment flow yet).

## Vercel (dashboard)

1. Import the GitHub repo in Vercel.
2. **Root Directory:** `web`. Framework preset: **Next.js**.
3. Environment variable: `NEXT_PUBLIC_API_URL=https://<your-railway-url>` (the server side of the app uses it too; `API_URL` overrides it there if you want a different internal address).
4. Deploy.

The dashboard keeps the session in httpOnly cookies and talks to the API through its own `/api/*` routes, so the browser holds no token. The live
inbox stream goes through `/api/events/<organization id>`; a Vercel function has a maximum duration, so the stream is cut now and then and the
browser reconnects by itself (the inbox also keeps polling, so nothing depends on the stream being up).

## Before you point customers at it

- `SECRET_KEY` and `ANALYTICS_API_KEY` are set, `ALLOW_UNAUTHENTICATED_CHAT=false`, `CORS_ORIGINS` is your dashboard.
- `LLM_PROVIDER=anthropic` with a key, and you accept `USE_MOCK_NLP=true` (or you have built an image with the `nlp` extra and the models).
- Nothing was deployed from this repository yet: this guide is the checklist for when the agency meeting has confirmed it.
