# Rihla voice agent (LiveKit)

Real-time voice for Rihla. LiveKit carries the audio; **the answers come from the existing orchestrator**
(`app/agent/orchestrator.py`: language detection, intent, tools, multilingual replies). Nothing of the agent logic is
rewritten: `livekit_agent.py` overrides one hook (`llm_node`) and hands each sentence to `AgentOrchestrator.process`.

```
caller ─► LiveKit room ─► STT ─► text ─► Rihla orchestrator ─► reply + language ─► TTS (in that language) ─► caller
```

## Run it next to uvicorn (Windows, development)

Add `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` to `.env` (LiveKit Cloud → Settings → Keys), then in a
second terminal, with the API running on port 8000 (or not: the local brain talks to the database directly):

```powershell
.\scripts\start_voice_agent.ps1            # = python -m app.voice_agent.livekit_agent start
.\scripts\start_voice_agent.ps1 console    # talk to it with this PC's microphone, no LiveKit server needed (untested)
```

Then open the [Agents Playground](https://agents-playground.livekit.io), pick your project and click *Connect*:
the agent joins the room, greets you in French, and answers in the language you speak.
The first start takes 20-45 s (the NLP models load once per worker, before any call).

## What runs where

| Mode | Brain | STT | TTS | Needs |
|---|---|---|---|---|
| **Local** (this PC) | in-process orchestrator + database | Whisper (local, auto fr/en/ar) | Cartesia if `CARTESIA_API_KEY`, else gTTS | LiveKit keys |
| **LiveKit Cloud** | the API over HTTP (`RIHLA_API_URL`) | Deepgram (fr/en) or Cartesia (one fixed language) | Cartesia or gTTS | a **public** API |

## Settings (`.env`)

| Variable | Meaning |
|---|---|
| `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` | your LiveKit Cloud project |
| `VOICE_BRAIN` | `local` or `http` (default: `local` when the `app` package is importable) |
| `RIHLA_API_URL` | the API for the http brain, default `http://localhost:8000` |
| `VOICE_STT` | `whisper` (default locally), `deepgram`, `cartesia` |
| `VOICE_TTS` | `cartesia` (default when its key is set) or `gtts` |
| `DEEPGRAM_API_KEY` / `CARTESIA_API_KEY` / `CARTESIA_VOICE_ID` | only for those providers |
| `VOICE_STT_LANGUAGE` | Cartesia STT only: `fr` (default) or `ar` |

## Why these providers

* **Whisper (local) is the default STT**: free, and the only option here that detects French / English / Arabic on every
  utterance. Deepgram's streaming models have **no Arabic**, and neither Deepgram nor Cartesia can auto-detect the language while
  streaming. Local Whisper `base` is slower (a few seconds per sentence on CPU) and weaker on Tunisian dialect.
* **Cartesia TTS** (free tier) has French, English **and Arabic** voices, switched per reply. Tunisian dialect is spoken as Arabic;
  Tunisian Latin is answered in French. gTTS (no key) is the fallback.

## Deploying to LiveKit Cloud

The cloud image cannot reach `localhost` or import the `app` package, so it needs **the API deployed on a public URL first**
(Railway, once the agency meeting is confirmed). Then:

```powershell
lk cloud auth                                   # once: signs you in and links your LiveKit project
lk agent create app/voice_agent --secrets RIHLA_API_URL=https://your-api.up.railway.app --secrets DEEPGRAM_API_KEY=... --secrets CARTESIA_API_KEY=...
lk agent logs app/voice_agent                   # watch it start
lk agent deploy app/voice_agent                 # later updates
```

`lk agent create` builds the `Dockerfile` in this folder (only this folder is uploaded; `.env` is excluded) and writes
`livekit.toml` next to it. Keys go in as `--secrets`, never into the image. `LIVEKIT_*` are injected by LiveKit Cloud.

## Calling from the web app

The mic button of the Next.js chat starts a call: the browser fetches a token from `GET /api/v1/voice/token?session_id=<id>`,
joins the LiveKit room named after the chat session (`livekit-client`), publishes the microphone and plays the agent's voice.
The agent uses the room name as its session id, so spoken and typed messages share one conversation; the chat reloads the
stored turns while the call runs. Click again to hang up.

* The token is signed with `LIVEKIT_URL` / `LIVEKIT_API_KEY` / `LIVEKIT_API_SECRET`, lives `VOICE_TOKEN_TTL_SECONDS` (600),
  allows joining one room and publishing the microphone only. The endpoint is public and limited to 10 tokens/minute per IP,
  because every token can start a billable agent job.
* `NEXT_PUBLIC_VOICE_MODE=livekit` (default) or `webspeech` (browser speech recognition only). With `livekit`, a 503 from
  the token endpoint (LiveKit not configured) or a browser without `getUserMedia` falls back to Web Speech.
* Restart the agent after updating: the session id used to be `voice-<room>`.

## Limits

* On Windows each call runs in a thread of one worker: fine for demos, one call at a time (the weather/exchange HTTP clients are
  shared). On Linux (Railway / LiveKit Cloud) each call gets its own process.
* Replies are cut to about 240 characters when spoken (a 300-character weather answer took 29 s to say).
* **Latency** with local Whisper `base` on CPU is about 7 s from the end of your sentence to the first word of the answer (measured
  on a warm worker). For 1-2 s, set `VOICE_STT=deepgram` (French/English only) and `DEEPGRAM_API_KEY`.
* Any call can be answered by the brain only as well as the transcription is: Whisper `base` can mis-hear Tunisian dialect.
