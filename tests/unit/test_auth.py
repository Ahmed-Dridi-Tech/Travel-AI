"""Passwords, JWTs, API keys and the signing-key setting. No credential is written in this file: every password and key is
random per test run."""

import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import HTTPException

from app.core import security
from app.core.config import MIN_SECRET_KEY_LENGTH, Settings, get_settings
from app.core.constants import DEMO_ORG_ID
from app.core.dependencies import ROLE_RANK, OrgContext


def random_password() -> str:
    return "Pw1!" + secrets.token_urlsafe(12)


# ------------------------------------------------------------------ passwords
def test_hash_is_not_the_password_and_is_salted() -> None:
    password = random_password()
    first, second = security.hash_password(password), security.hash_password(password)
    assert password not in first and first != second  # a new salt every time
    assert first.startswith("$2")  # bcrypt


def test_verify_password_accepts_the_right_one() -> None:
    password = random_password()
    assert security.verify_password(password, security.hash_password(password)) is True


def test_verify_password_rejects_a_wrong_one() -> None:
    hashed = security.hash_password(random_password())
    assert security.verify_password(random_password(), hashed) is False


def test_verify_password_is_case_sensitive() -> None:
    password = "Ab" + secrets.token_hex(6)
    assert security.verify_password(password.swapcase(), security.hash_password(password)) is False


def test_verify_password_never_raises_on_a_malformed_hash() -> None:
    assert security.verify_password(random_password(), "not-a-bcrypt-hash") is False
    assert security.verify_password(random_password(), "") is False


def test_unicode_passwords_work() -> None:
    password = "كلمة-" + secrets.token_hex(4) + "-é"
    assert security.verify_password(password, security.hash_password(password))


def test_password_over_72_bytes_is_refused_not_truncated() -> None:
    too_long = "a" * (security.MAX_PASSWORD_BYTES + 1)
    with pytest.raises(ValueError):
        security.hash_password(too_long)
    assert security.verify_password(too_long, security.hash_password("a" * security.MAX_PASSWORD_BYTES)) is False


def test_constant_time_check_handles_an_unknown_user() -> None:
    assert security.verify_password_constant_time(random_password(), None) is False
    password = random_password()
    assert security.verify_password_constant_time(password, security.hash_password(password)) is True


# ------------------------------------------------------------------ JWT
def test_access_token_round_trip() -> None:
    subject = str(uuid.uuid4())
    claims = security.decode_token(security.create_access_token({"sub": subject}), expected_type=security.ACCESS)
    assert claims["sub"] == subject and claims["type"] == "access" and claims["jti"]


def test_refresh_token_round_trip_and_longer_life() -> None:
    subject = str(uuid.uuid4())
    refresh = security.decode_token(security.create_refresh_token({"sub": subject}), expected_type=security.REFRESH)
    access = security.decode_token(security.create_access_token({"sub": subject}))
    assert refresh["type"] == "refresh" and refresh["exp"] > access["exp"]


def test_expired_token_is_a_401() -> None:
    token = security.create_access_token({"sub": str(uuid.uuid4())}, expires_delta=timedelta(seconds=-5))
    with pytest.raises(HTTPException) as caught:
        security.decode_token(token)
    assert caught.value.status_code == 401


def test_garbage_token_is_a_401() -> None:
    for garbage in ("", "abc", "a.b.c", secrets.token_urlsafe(40)):
        with pytest.raises(HTTPException) as caught:
            security.decode_token(garbage)
        assert caught.value.status_code == 401


def test_token_signed_with_another_key_is_a_401() -> None:
    forged = jwt.encode(
        {"sub": str(uuid.uuid4()), "type": "access", "iat": datetime.now(timezone.utc), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
        secrets.token_urlsafe(48), algorithm="HS256",
    )
    with pytest.raises(HTTPException) as caught:
        security.decode_token(forged)
    assert caught.value.status_code == 401


def test_tampered_payload_is_a_401() -> None:
    header, payload, signature = security.create_access_token({"sub": str(uuid.uuid4())}).split(".")
    flipped = payload[:-2] + ("AA" if payload[-2:] != "AA" else "BB")
    with pytest.raises(HTTPException) as caught:
        security.decode_token(f"{header}.{flipped}.{signature}")
    assert caught.value.status_code == 401


def test_unsigned_alg_none_token_is_a_401() -> None:
    unsigned = jwt.encode({"sub": str(uuid.uuid4()), "exp": datetime.now(timezone.utc) + timedelta(hours=1), "iat": datetime.now(timezone.utc)}, key=None, algorithm="none")
    with pytest.raises(HTTPException) as caught:
        security.decode_token(unsigned)
    assert caught.value.status_code == 401


def test_a_refresh_token_cannot_be_used_as_an_access_token() -> None:
    refresh = security.create_refresh_token({"sub": str(uuid.uuid4())})
    with pytest.raises(HTTPException) as caught:
        security.decode_token(refresh, expected_type=security.ACCESS)
    assert caught.value.status_code == 401


def test_token_without_a_subject_is_a_401() -> None:
    now = datetime.now(timezone.utc)
    token = jwt.encode({"type": "access", "iat": now, "exp": now + timedelta(hours=1)}, get_settings().secret_key, algorithm="HS256")
    with pytest.raises(HTTPException) as caught:
        security.decode_token(token)
    assert caught.value.status_code == 401


def test_401_carries_the_bearer_challenge() -> None:
    with pytest.raises(HTTPException) as caught:
        security.decode_token("nope")
    assert caught.value.headers == {"WWW-Authenticate": "Bearer"}


def test_every_token_is_unique() -> None:
    subject = str(uuid.uuid4())
    assert security.create_access_token({"sub": subject}) != security.create_access_token({"sub": subject})


# ------------------------------------------------------------------ API keys
def test_generated_api_key_shape() -> None:
    full, prefix, hashed = security.generate_api_key()
    assert full.startswith("rihla_live_") and len(full) == len("rihla_live_") + 32
    assert len(prefix) == 8 and full[len("rihla_live_"):].startswith(prefix)
    assert hashed == security.hash_api_key(full) and full not in hashed and len(hashed) == 64


def test_api_keys_are_unique() -> None:
    assert len({security.generate_api_key()[0] for _ in range(20)}) == 20


def test_key_prefix_of_recognises_only_our_shape() -> None:
    full, prefix, _ = security.generate_api_key()
    assert security.key_prefix_of(full) == prefix
    assert security.key_prefix_of("rihla_live_short") is None
    assert security.key_prefix_of(secrets.token_urlsafe(40)) is None
    assert security.key_prefix_of("") is None


def test_hash_api_key_is_deterministic_and_sensitive() -> None:
    full, _, hashed = security.generate_api_key()
    assert security.hash_api_key(full) == hashed
    assert security.hash_api_key(full + "x") != hashed


# ------------------------------------------------------------------ settings
def test_production_refuses_a_short_or_missing_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    for bad in ("", "short", "x" * (MIN_SECRET_KEY_LENGTH - 1)):
        monkeypatch.setenv("SECRET_KEY", bad)
        with pytest.raises(ValueError, match="SECRET_KEY"):
            Settings(_env_file=None)


def test_production_accepts_a_long_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    key = secrets.token_urlsafe(48)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", key)
    assert Settings(_env_file=None).secret_key == key


def test_development_without_a_secret_gets_a_random_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SECRET_KEY", "")
    generated = Settings(_env_file=None).secret_key
    assert len(generated) >= MIN_SECRET_KEY_LENGTH and generated == Settings(_env_file=None).secret_key  # stable within the process


def test_auth_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ACCESS_TOKEN_EXPIRE_MINUTES", "REFRESH_TOKEN_EXPIRE_DAYS", "ALLOW_UNAUTHENTICATED_CHAT", "DEMO_ORG_ID"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert (s.access_token_expire_minutes, s.refresh_token_expire_days, s.allow_unauthenticated_chat) == (60, 7, True)
    assert uuid.UUID(s.demo_org_id) == DEMO_ORG_ID


def test_token_lifetime_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "5")
    get_settings.cache_clear()
    claims = security.decode_token(security.create_access_token({"sub": str(uuid.uuid4())}))
    assert claims["exp"] - claims["iat"] == 300


# ------------------------------------------------------------------ roles and context
def test_role_order() -> None:
    assert ROLE_RANK["viewer"] < ROLE_RANK["operator"] < ROLE_RANK["admin"] < ROLE_RANK["owner"]


def test_org_context_is_immutable() -> None:
    ctx = OrgContext(DEMO_ORG_ID, "demo")
    with pytest.raises(AttributeError):
        ctx.org_id = uuid.uuid4()  # type: ignore[misc]
    assert ctx.actor_name is None
