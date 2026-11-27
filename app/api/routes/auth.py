"""Authentication: register, login, refresh, logout, and who am I."""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.core.ratelimit import RateLimiter
from app.core.security import (
    REFRESH,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password_constant_time,
)
from app.database.models import User
from app.database.models.base import utcnow
from app.database.session import get_db
from app.schemas.auth import (
    AccessTokenResponse,
    LoginRequest,
    LoginResponse,
    MembershipOut,
    MeResponse,
    OrganizationOut,
    RefreshRequest,
    RegisterRequest,
    RegisterResponse,
    UserOut,
)
from app.services import audit_service
from app.services.identity_service import active_memberships, create_organization, find_user_by_email

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

# In-memory and per process: enough to make guessing passwords or mass-creating accounts slow.
login_limiter = RateLimiter(10, 60.0)  # attempts per client address and e-mail per minute
register_limiter = RateLimiter(20, 60.0)  # registrations per client address per minute

INVALID_LOGIN = "Invalid email or password"


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _tokens(user: User) -> tuple[str, str]:
    claims = {"sub": str(user.id)}
    return create_access_token(claims), create_refresh_token(claims)


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, request: Request, db: AsyncSession = Depends(get_db)) -> RegisterResponse:
    """A new user, their organization (they are its owner) and a first pair of tokens."""
    ip = _client_ip(request)
    if not register_limiter.allow(ip):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many sign-ups, try again in a minute")
    if await find_user_by_email(db, body.email) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this e-mail already exists")
    user = User(email=body.email, hashed_password=hash_password(body.password), full_name=body.full_name, last_login_at=utcnow())
    try:
        async with db.begin_nested():  # a concurrent sign-up with the same e-mail loses on the unique index, not with a 500
            db.add(user)
            await db.flush()
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this e-mail already exists") from None
    organization = await create_organization(db, body.org_name, body.industry, user.id)
    await audit_service.record(
        db, "auth.registered", organization_id=organization.id, user_id=user.id, resource_type="organization",
        resource_id=organization.id, ip_address=ip,
    )
    access, refresh = _tokens(user)
    return RegisterResponse(
        access_token=access, refresh_token=refresh, user=UserOut.model_validate(user),
        organization=OrganizationOut.model_validate(organization),
    )


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)) -> LoginResponse:
    """E-mail and password for a pair of tokens and the organizations the user belongs to."""
    ip = _client_ip(request)
    if not login_limiter.allow(f"{ip}|{body.email}"):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts, try again in a minute")
    user = await find_user_by_email(db, body.email)
    # same work and same answer whether the e-mail is unknown, the password wrong or the account disabled
    password_ok = verify_password_constant_time(body.password, user.hashed_password if user else None)
    if user is None or not password_ok or not user.is_active:
        logger.info("Failed login from %s", ip)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, INVALID_LOGIN, headers={"WWW-Authenticate": "Bearer"})
    user.last_login_at = utcnow()
    memberships = await active_memberships(db, user.id)
    await audit_service.record(
        db, "auth.login", organization_id=memberships[0].organization_id if len(memberships) == 1 else None,
        user_id=user.id, resource_type="user", resource_id=user.id, ip_address=ip,
    )
    access, refresh = _tokens(user)
    return LoginResponse(
        access_token=access, refresh_token=refresh, user=UserOut.model_validate(user),
        organization=[MembershipOut(organization=OrganizationOut.model_validate(m.organization), role=m.role) for m in memberships],
    )


@router.post("/refresh", response_model=AccessTokenResponse)
async def refresh(body: RefreshRequest, db: AsyncSession = Depends(get_db)) -> AccessTokenResponse:
    """A new access token for a valid refresh token (an access token is refused here, as a refresh token is elsewhere)."""
    claims = decode_token(body.refresh_token, expected_type=REFRESH)
    try:
        user = await db.get(User, uuid.UUID(str(claims["sub"])))
    except ValueError:
        user = None
    if user is None or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    return AccessTokenResponse(access_token=create_access_token({"sub": str(user.id)}))


@router.post("/logout")
async def logout() -> dict[str, str]:
    """Stateless for now: the client discards its tokens. A server-side blocklist comes with the refresh-token table."""
    return {"detail": "Logged out"}


@router.get("/me", response_model=MeResponse)
async def me(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> MeResponse:
    """The signed-in user and their organizations with the role in each."""
    memberships = await active_memberships(db, user.id)
    return MeResponse(
        user=UserOut.model_validate(user),
        memberships=[MembershipOut(organization=OrganizationOut.model_validate(m.organization), role=m.role) for m in memberships],
    )
