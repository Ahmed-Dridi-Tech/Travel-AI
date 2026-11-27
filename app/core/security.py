"""Passwords, JWTs and API keys. Nothing here logs or returns a secret."""

import hashlib
import secrets
import string
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import bcrypt
import jwt
from fastapi import HTTPException, status

from app.core.config import get_settings

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60  # defaults; the settings (ACCESS_TOKEN_EXPIRE_MINUTES, ...) win
REFRESH_TOKEN_EXPIRE_DAYS = 7
ACCESS = "access"
REFRESH = "refresh"

MAX_PASSWORD_BYTES = 72  # bcrypt ignores everything after 72 bytes: longer passwords are refused, never silently cut
API_KEY_PREFIX = "rihla_live_"
API_KEY_RANDOM_CHARS = 32
API_KEY_SHOWN_CHARS = 8
_ALPHABET = string.ascii_letters + string.digits


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    """bcrypt hash (salted, work factor 12)."""
    raw = password.encode("utf-8")
    if len(raw) > MAX_PASSWORD_BYTES:
        raise ValueError(f"password is longer than {MAX_PASSWORD_BYTES} bytes")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(plain: str, hashed: str) -> bool:
    """True when `plain` matches `hashed`. A malformed hash or an over-long password is simply False, never an error."""
    try:
        raw = plain.encode("utf-8")
        return len(raw) <= MAX_PASSWORD_BYTES and bcrypt.checkpw(raw, hashed.encode("ascii"))
    except (ValueError, TypeError):
        return False


@lru_cache(maxsize=1)
def _timing_dummy_hash() -> str:
    """A hash to compare against when the e-mail is unknown, so "no such user" and "wrong password" take the same time."""
    return hash_password(secrets.token_urlsafe(16))


def verify_password_constant_time(plain: str, hashed: str | None) -> bool:
    """Like verify_password, but spends the same effort when there is no hash (unknown user)."""
    if hashed is None:
        verify_password(plain, _timing_dummy_hash())
        return False
    return verify_password(plain, hashed)


# ------------------------------------------------------------------ tokens
def _encode(data: dict[str, Any], token_type: str, lifetime: timedelta) -> str:
    now = datetime.now(timezone.utc)
    claims = {**data, "type": token_type, "iat": now, "exp": now + lifetime, "jti": uuid.uuid4().hex}
    return jwt.encode(claims, get_settings().secret_key, algorithm=ALGORITHM)


def create_access_token(data: dict[str, Any], expires_delta: timedelta | None = None) -> str:
    """Short-lived token sent on every request (`Authorization: Bearer`)."""
    lifetime = expires_delta if expires_delta is not None else timedelta(minutes=get_settings().access_token_expire_minutes)
    return _encode(data, ACCESS, lifetime)


def create_refresh_token(data: dict[str, Any]) -> str:
    """Long-lived token that can only be exchanged for a new access token."""
    return _encode(data, REFRESH, timedelta(days=get_settings().refresh_token_expire_days))


def _unauthorized(detail: str = "Invalid or expired token") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def decode_token(token: str, expected_type: str | None = None) -> dict[str, Any]:
    """The token's claims. Raises HTTP 401 for a bad signature, an expired token, garbage, a missing subject, or (when
    `expected_type` is given) a token of the other kind (a refresh token cannot be used as an access token)."""
    try:
        claims = jwt.decode(
            token, get_settings().secret_key, algorithms=[ALGORITHM], options={"require": ["exp", "iat", "sub"]}
        )
    except jwt.PyJWTError:
        raise _unauthorized() from None
    if expected_type is not None and claims.get("type") != expected_type:
        raise _unauthorized()
    return claims


# ------------------------------------------------------------------ API keys
def hash_api_key(key: str) -> str:
    """SHA-256 of the full key. The keys are 190 random bits, so a fast hash is safe (nothing to brute-force) and it is
    deterministic, which lets the request look the key up by its hash instead of testing every stored key."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """(full_key, key_prefix, key_hash). The full key is `rihla_live_` + 32 random characters and is shown once.
    key_prefix = the first 8 random characters (every key starts with the same `rihla_live_`, which would identify
    nothing); the UI shows `rihla_live_<prefix>...`."""
    random_part = "".join(secrets.choice(_ALPHABET) for _ in range(API_KEY_RANDOM_CHARS))
    full_key = API_KEY_PREFIX + random_part
    return full_key, random_part[:API_KEY_SHOWN_CHARS], hash_api_key(full_key)


def key_prefix_of(full_key: str) -> str | None:
    """The stored prefix of a presented key, or None when it is not shaped like one of ours."""
    if not full_key.startswith(API_KEY_PREFIX) or len(full_key) != len(API_KEY_PREFIX) + API_KEY_RANDOM_CHARS:
        return None
    return full_key[len(API_KEY_PREFIX):][:API_KEY_SHOWN_CHARS]
