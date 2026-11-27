"""Application settings loaded from environment variables / .env."""

import secrets
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import quote_plus

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.constants import DEMO_ORG_ID

MIN_SECRET_KEY_LENGTH = 32
_EPHEMERAL_SECRET_KEY = secrets.token_urlsafe(48)  # one per process, so clearing the settings cache does not invalidate tokens


class Settings(BaseSettings):
    """Typed, validated configuration. Secrets default to empty and are never hardcoded."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    # App
    app_name: str = "travel-ai"
    app_env: Literal["development", "test", "production"] = "development"
    app_version: str = "0.1.0"
    debug: bool = False
    log_level: str = "INFO"
    log_json: bool = False
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Vercel preview/production URLs (a literal "*.vercel.app" in cors_origins would not match anything).
    cors_origin_regex: str = r"https://[a-z0-9-]+\.vercel\.app"

    # Database
    postgres_user: str = "travel"
    postgres_password: str = ""
    postgres_db: str = "travel_ai"
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    database_url: str = ""

    # LLM
    llm_provider: Literal["mock", "anthropic", "gemini"] = "mock"
    llm_timeout_seconds: float = 20.0
    llm_max_tool_iterations: int = Field(default=4, ge=1, le=10)
    llm_max_tokens: int = Field(default=500, ge=50, le=4000)
    llm_temperature: float = Field(default=0.3, ge=0.0, le=1.0)  # not sent to Anthropic (rejected since 2026-10-21)
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-5-5"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # External APIs
    openweather_api_key: str = ""
    openweather_base_url: str = "https://api.openweathermap.org"
    exchange_rate_api_key: str = ""
    exchangerate_base_url: str = "https://v6.exchangerate-api.com/v6"
    http_timeout_seconds: float = 8.0
    cache_ttl_weather_seconds: int = 900
    cache_ttl_exchange_seconds: int = 3600

    # NLP
    fasttext_model_path: str = "data/models/lid.176.bin"
    embedding_model_name: str = "paraphrase-multilingual-mpnet-base-v2"
    intent_model_path: str = "data/models/intent_classifier.pkl"
    intent_labels_path: str = "data/models/intent_labels.pkl"
    intent_config_path: str = "data/models/intent_config.json"
    gazetteer_path: str = "data/destinations_gazetteer.json"
    spacy_model_name: str = "xx_ent_wiki_sm"
    intent_confidence_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    ood_threshold: float = Field(default=0.35, ge=0.0, le=1.0)

    # Frontend
    api_base_url: str = "http://localhost:8000"
    dashboard_password: str = ""  # empty = dashboard locked (no built-in default password)

    # Deployment
    use_mock_nlp: bool = False  # True on the lean (no-ML) deployment: keyword-based MockNLPPipeline
    analytics_api_key: str = ""  # when set, GET /api/v1/analytics requires header X-API-Key

    # Amadeus Self-Service (sandbox keys are free); flight search is skipped when either is unset
    amadeus_api_key: str | None = None
    amadeus_api_secret: str | None = None

    # Hotel search: TripAdvisor Scraper API on RapidAPI (one key for all RapidAPI APIs); hotel search is off when unset
    rapidapi_key: str | None = None
    tripadvisor_host: str = "tripadvisor-scraper.p.rapidapi.com"
    tripadvisor_detail_lookups: int = 3  # top offers completed with /hotels/detail (amenities, breakfast): 1 request each

    # WhatsApp confirmations via the Twilio sandbox (free; each customer must first send "join <word>" to the sandbox number)
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_whatsapp_from: str = "whatsapp:+14155238886"  # the Twilio sandbox number

    # Voice mode (local Whisper speech-to-text; gTTS needs no key)
    whisper_model: str = "base"

    # LiveKit real-time voice: the browser joins a room with a short-lived token minted here; the voice agent (app/voice_agent)
    # joins the same room. Without these three, GET /api/v1/voice/token answers 503 and the web app falls back to Web Speech.
    livekit_url: str | None = None
    livekit_api_key: str | None = None
    livekit_api_secret: str | None = None
    voice_token_ttl_seconds: int = 600
    # Demo-grade multi-industry switch: only the agent's name, greeting and persona change (intents and tools stay travel).
    # travel | medical | realestate; a chat request may override it with its own `industry`.
    agent_industry: str = "travel"
    # Ask for name, phone and callback time before a flight/hotel request is recorded (off only for tests and demos).
    require_contact_details: bool = True

    # Phase 3: the outbox processor delivers queued events (WhatsApp messages, workflow starts and delays) with retries.
    # WHATSAPP_PROVIDER: "log" (only logs the message: the default) | "twilio" | "buzzbip".
    whatsapp_provider: str = "log"
    buzzbip_api_key: str | None = None  # required when WHATSAPP_PROVIDER=buzzbip; never logged
    buzzbip_api_url: str = "https://api.buzzbip.com/v1"
    # Calendar: "log" (the default: logs the call, returns a mock event) | "google" (a stub until Phase 6).
    calendar_provider: str = "log"
    google_calendar_id: str | None = None
    google_service_account_json: str | None = None
    # The clinic of the healthcare pack: one global configuration for now (per-organization settings come in Phase 6).
    clinic_name: str = "Clinique"
    clinic_address: str = "Non configuré"
    clinic_phone: str = "Non configuré"
    clinic_hours: str = "Non configuré"
    clinic_specialties: str = ""  # comma-separated
    outbox_enabled: bool = True
    outbox_poll_seconds: float = 10.0
    outbox_batch_size: int = 20

    # Authentication (Phase 1). SECRET_KEY signs the JWTs: required (>= 32 characters) when APP_ENV=production. In
    # development an empty value gets a random per-process key (sessions end when the server restarts).
    secret_key: str = ""
    access_token_expire_minutes: int = Field(default=60, ge=1)
    refresh_token_expire_days: int = Field(default=7, ge=1)
    # The organization an unauthenticated request belongs to (the demo), and whether the public chat may run without
    # credentials. Set ALLOW_UNAUTHENTICATED_CHAT=false in production.
    demo_org_id: str = str(DEMO_ORG_ID)
    # Where uploaded knowledge documents are kept: <upload_dir>/<organization id>/<document id>/<file>. Relative paths start at the project root.
    upload_dir: str = "data/uploads"
    allow_unauthenticated_chat: bool = True

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept a comma-separated string (the .env format) as well as a list."""
        if isinstance(value, str):
            return [o.strip() for o in value.split(",") if o.strip()]
        return value

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def _build_database_url(self) -> "Settings":
        """Compose DATABASE_URL from POSTGRES_* parts unless one was provided explicitly."""
        for prefix in ("postgres://", "postgresql://"):  # hosts (Railway, Heroku) hand out the plain scheme
            if self.database_url.startswith(prefix):
                self.database_url = "postgresql+psycopg://" + self.database_url[len(prefix):]
        if not self.database_url:
            self.database_url = (
                f"postgresql+psycopg://{quote_plus(self.postgres_user)}:"
                f"{quote_plus(self.postgres_password)}@{self.postgres_host}:"
                f"{self.postgres_port}/{self.postgres_db}"
            )
        return self

    @model_validator(mode="after")
    def _check_secret_key(self) -> "Settings":
        """Production refuses to boot with a missing or short signing key; elsewhere an empty key becomes a random one."""
        if self.is_production:
            if len(self.secret_key) < MIN_SECRET_KEY_LENGTH:
                raise ValueError(f"SECRET_KEY must be at least {MIN_SECRET_KEY_LENGTH} characters when APP_ENV=production")
        elif not self.secret_key:
            self.secret_key = _EPHEMERAL_SECRET_KEY
        return self

    @property
    def is_production(self) -> bool:
        """True when running with APP_ENV=production."""
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide cached Settings instance (override in tests via cache_clear)."""
    return Settings()
