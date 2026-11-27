"""Authentication and organization API schemas.

Response models list their fields explicitly: `hashed_password` and `key_hash` have no field here, so no route can leak
them by returning a database row."""

import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import INDUSTRIES
from app.core.security import API_KEY_PREFIX, MAX_PASSWORD_BYTES

MIN_PASSWORD_LENGTH = 8
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email(value: str) -> str:
    value = value.strip().lower()
    if len(value) > 254 or not _EMAIL.match(value):
        raise ValueError("not a valid e-mail address")
    return value


def _password(value: str) -> str:
    if len(value) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
    return value


def _industry(value: str | None) -> str | None:
    if value is not None and value not in INDUSTRIES:
        raise ValueError(f"industry must be one of {', '.join(INDUSTRIES)}")
    return value


# ------------------------------------------------------------------ requests
class RegisterRequest(BaseModel):
    email: str
    password: str
    full_name: str | None = Field(default=None, max_length=100)
    org_name: str = Field(min_length=2, max_length=100)
    industry: str = "travel"

    _email = field_validator("email")(_email)
    _password = field_validator("password")(_password)
    _industry = field_validator("industry")(_industry)

    @field_validator("full_name")
    @classmethod
    def _full_name(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("org_name")
    @classmethod
    def _org_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("organization name must be at least 2 characters")
        return value


class LoginRequest(BaseModel):
    email: str
    password: str = Field(max_length=200)

    _email = field_validator("email")(_email)


class RefreshRequest(BaseModel):
    refresh_token: str


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    industry: str = "travel"

    _industry = field_validator("industry")(_industry)


class OrganizationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    industry: str | None = None
    settings: dict[str, Any] | None = None

    _industry = field_validator("industry")(_industry)


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


# ------------------------------------------------------------------ responses
class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str | None
    is_active: bool
    is_verified: bool
    created_at: datetime
    last_login_at: datetime | None


class OrganizationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    industry: str
    plan: str
    status: str
    settings: dict[str, Any]
    created_at: datetime


class MembershipOut(BaseModel):
    organization: OrganizationOut
    role: str


class RegisterResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserOut
    organization: OrganizationOut


class LoginResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserOut
    organization: list[MembershipOut]


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class MeResponse(BaseModel):
    user: UserOut
    memberships: list[MembershipOut]


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str | None
    role: str
    is_active: bool
    joined_at: datetime


class ApiKeyOut(BaseModel):
    """What the list shows: enough to recognise a key, never the key."""

    id: uuid.UUID
    name: str
    key_prefix: str
    display: str  # rihla_live_<prefix>...
    is_active: bool
    last_used_at: datetime | None
    expires_at: datetime | None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    """Returned once, when the key is created: `key` is the only time the full value exists."""

    key: str


def api_key_display(prefix: str) -> str:
    return f"{API_KEY_PREFIX}{prefix}..."
