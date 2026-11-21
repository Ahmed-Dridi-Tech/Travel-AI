# syntax=docker/dockerfile:1
# LiveKit Cloud builds this image from the folder you pass to `lk agent create` (this one).
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    VOICE_BRAIN=http

# Non-root user, as LiveKit Cloud expects.
ARG UID=10001
RUN adduser --disabled-password --gecos "" --home "/app" --shell "/sbin/nologin" --uid "${UID}" appuser

# Build tools for the few packages that compile on slim images.
RUN apt-get update && apt-get install -y --no-install-recommends gcc g++ python3-dev && rm -rf /var/lib/apt/lists/*

USER appuser
WORKDIR /app

COPY --chown=appuser:appuser requirements.txt .
RUN pip install --user --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser . .

# Fetch the plugins' model files at build time, so a call never waits for a download.
RUN python livekit_agent.py download-files

CMD ["python", "livekit_agent.py", "start"]
