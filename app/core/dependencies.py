"""Request dependencies: who is calling, and for which organization.

Two layers:
- the building blocks from the Phase 1 spec (`get_current_user`, `get_current_org_member`, `get_org_from_api_key`,
  `require_role`), for routes that name the organization in their path;
- `resolve_org_context`, for the existing endpoints (chat, voice token, analytics, inquiries) that keep their URLs and
  accept a JWT, an organization API key, the legacy shared key, or (public chat only) nothing at all.

The organization is never kept in a global or context variable: every route gets an `OrgContext` and passes its
`org_id` down explicitly.
"""

import hmac
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import Depends, Header, HTTPException, Path, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.security import ACCESS, decode_token, hash_api_key, key_prefix_of
from app.database.models import ApiKey, Membership, Organization, User
from app.database.session import get_db

bearer_scheme = HTTPBearer(auto_error=False)  # auto_error off: a missing token is not always an error (demo chat)

ROLE_RANK = {"viewer": 1, "operator": 2, "admin": 3, "owner": 4}
AGENCY_MIN_ROLE = "operator"  # analytics and inquiries: viewers cannot see customer data or decide
API_KEY_TOUCH_INTERVAL = timedelta(minutes=5)  # last_used_at is refreshed at most this often (no write per request)

Source = Literal["jwt", "api_key", "legacy_key", "demo"]


@dataclass(frozen=True)
class OrgContext:
    """The resolved caller. `org_id` is what every query must be filtered on."""

    org_id: uuid.UUID
    source: Source
    user: User | None = None
    role: str | None = None  # None for API keys and the demo
    api_key_id: uuid.UUID | None = None

    @property
    def actor_name(self) -> str | None:
        """Who to record as the decider of an inquiry: the signed-in user's name or e-mail, never client-supplied text."""
        return (self.user.full_name or self.user.email) if self.user else None


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


def _forbidden(detail: str = "You do not have access to this organization") -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)


# ------------------------------------------------------------------ building blocks
async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme), db: AsyncSession = Depends(get_db),
) -> User:
    """The signed-in user (HTTP 401 for no token, a bad or expired token, an unknown or deactivated user)."""
    if credentials is None:
        raise _unauthorized()
    return await _user_from_token(db, credentials.credentials)


async def _user_from_token(db: AsyncSession, token: str) -> User:
    claims = decode_token(token, expected_type=ACCESS)
    try:
        user_id = uuid.UUID(str(claims["sub"]))
    except ValueError:
        raise _unauthorized("Invalid or expired token") from None
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized("Invalid or expired token")
    return user


async def _membership(db: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID) -> Membership | None:
    stmt = select(Membership).where(
        Membership.user_id == user_id, Membership.organization_id == org_id, Membership.is_active.is_(True)
    )
    membership = (await db.execute(stmt)).scalar_one_or_none()
    if membership is not None and membership.organization.status != "active":
        return None  # a suspended or deleted organization is closed to its members too
    return membership


async def get_current_org_member(
    org_id: uuid.UUID = Path(...), user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> Membership:
    """The caller's active membership of the organization named in the path (HTTP 403 when they are not a member)."""
    membership = await _membership(db, user.id, org_id)
    if membership is None:
        raise _forbidden()
    return membership


async def member_from_header_or_query_token(
    db: AsyncSession, org_id: uuid.UUID, credentials: HTTPAuthorizationCredentials | None, query_token: str | None, *, min_role: str = "viewer",
) -> Membership:
    """The caller's membership of the organization, for a route a browser's EventSource calls (it cannot send an Authorization header).
    The Authorization header wins; without one the `token` query parameter is used. Either way it is the same access token, decoded and
    checked the same way as everywhere else (type, signature, expiry, active user), then membership and role: no shortcut for the query
    form. A refresh token, or anything else, is a 401."""
    raw = credentials.credentials if credentials is not None else (query_token or "").strip()
    if not raw:
        raise _unauthorized()
    user = await _user_from_token(db, raw)
    membership = await _membership(db, user.id, org_id)
    if membership is None:
        raise _forbidden()
    if ROLE_RANK.get(membership.role, 0) < ROLE_RANK[min_role]:
        raise _forbidden("Your role does not allow this action")
    return membership


def require_role(*roles: str):  # type: ignore[no-untyped-def]
    """Dependency factory: `Depends(require_role("admin", "owner"))` answers 403 for any other role."""

    async def checker(member: Membership = Depends(get_current_org_member)) -> Membership:
        if member.role not in roles:
            raise _forbidden("Your role does not allow this action")
        return member

    return checker


async def _api_key_row(db: AsyncSession, presented: str) -> ApiKey | None:
    prefix = key_prefix_of(presented)
    if prefix is None:
        return None
    candidate = hash_api_key(presented)
    rows = (await db.execute(select(ApiKey).where(ApiKey.key_prefix == prefix, ApiKey.is_active.is_(True)))).scalars().all()
    now = datetime.now(timezone.utc)
    for row in rows:
        if hmac.compare_digest(row.key_hash, candidate) and (row.expires_at is None or row.expires_at > now):
            if row.last_used_at is None or now - row.last_used_at > API_KEY_TOUCH_INTERVAL:
                row.last_used_at = now
            return row
    return None


async def get_org_from_api_key(
    x_api_key: str = Header(alias="X-API-Key"), db: AsyncSession = Depends(get_db),
) -> Organization:
    """The organization an API key belongs to (HTTP 401 for an unknown, revoked or expired key)."""
    row = await _api_key_row(db, x_api_key)
    organization = await db.get(Organization, row.organization_id) if row is not None else None
    if organization is None or organization.status != "active":
        raise _unauthorized("Invalid API key")
    return organization


# ------------------------------------------------------------------ the organization of an existing endpoint
def _legacy_key_matches(presented: str) -> bool:
    expected = get_settings().analytics_api_key
    return bool(expected) and hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


async def resolve_org_context(
    db: AsyncSession,
    *,
    credentials: HTTPAuthorizationCredentials | None,
    x_api_key: str | None,
    x_org_id: str | None,
    org_hint: uuid.UUID | None = None,
    public: bool,
    min_role: str = "viewer",
) -> OrgContext:
    """Work out who is calling and for which organization.

    1. Bearer JWT: the user's organization is `org_hint` (request body) or `X-Org-Id`; a user with a single membership
       needs neither. Not a member -> 403; role below `min_role` -> 403.
    2. `X-API-Key`: an organization API key, or the legacy shared ANALYTICS_API_KEY (-> the demo organization). Unknown -> 401.
    3. Nothing: `public` endpoints (chat, history, voice token) use the demo organization while
       ALLOW_UNAUTHENTICATED_CHAT is true. The agency endpoints use it only in development and only when no legacy key
       is configured: production, or a configured key, answers 401.
    """
    settings = get_settings()
    api_key = (x_api_key or "").strip()

    if credentials is not None:
        user = await _user_from_token(db, credentials.credentials)
        wanted = org_hint or _parse_org_header(x_org_id)
        if wanted is None:
            memberships = (
                await db.execute(select(Membership).where(Membership.user_id == user.id, Membership.is_active.is_(True)))
            ).scalars().all()
            active = [m for m in memberships if m.organization.status == "active"]
            if len(active) != 1:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Specify the organization (X-Org-Id header or org_id)")
            membership: Membership | None = active[0]
        else:
            membership = await _membership(db, user.id, wanted)
        if membership is None:
            raise _forbidden()
        if ROLE_RANK.get(membership.role, 0) < ROLE_RANK[min_role]:
            raise _forbidden("Your role does not allow this action")
        return OrgContext(membership.organization_id, "jwt", user=user, role=membership.role)

    if api_key:
        if _legacy_key_matches(api_key):
            return OrgContext(uuid.UUID(settings.demo_org_id), "legacy_key")
        row = await _api_key_row(db, api_key)
        organization = await db.get(Organization, row.organization_id) if row is not None else None
        if organization is None or organization.status != "active":
            raise _unauthorized("Invalid API key")
        return OrgContext(organization.id, "api_key", api_key_id=row.id)  # type: ignore[union-attr]

    if public:
        if settings.allow_unauthenticated_chat:
            return OrgContext(uuid.UUID(settings.demo_org_id), "demo")
        raise _unauthorized()
    if settings.analytics_api_key or settings.is_production:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key")
    return OrgContext(uuid.UUID(settings.demo_org_id), "demo")  # development: open, as before the keys existed


def _parse_org_header(value: str | None) -> uuid.UUID | None:
    if not value or not value.strip():
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "X-Org-Id must be an organization id") from None


async def get_agency_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_api_key: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> OrgContext:
    """Analytics and inquiries: a JWT (operator or above), an organization API key, or the legacy shared key."""
    return await resolve_org_context(
        db, credentials=credentials, x_api_key=x_api_key, x_org_id=x_org_id, public=False, min_role=AGENCY_MIN_ROLE
    )


async def get_public_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_api_key: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> OrgContext:
    """Chat, history, voice token: a JWT, an API key, or nothing (the demo organization)."""
    return await resolve_org_context(db, credentials=credentials, x_api_key=x_api_key, x_org_id=x_org_id, public=True)
