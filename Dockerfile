# The API image for Railway (and any Docker host). Lean on purpose: no torch / sentence-transformers / spaCy / fastText (see
# requirements.txt), so set USE_MOCK_NLP=true on the service. Nothing secret is copied in: .dockerignore keeps .env* out, and every
# setting arrives as an environment variable at run time.
FROM python:3.10.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

EXPOSE 8000

# Migrations first, then the API. $PORT is set by Railway; 8000 when run by hand.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
