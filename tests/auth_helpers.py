"""Shared by the auth and tenant-isolation tests. Every e-mail, password and organization name is random per call, so no
credential or tenant name is written in any test."""

import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db


def random_email() -> str:
    return f"user-{secrets.token_hex(6)}@example.test"


def random_password() -> str:
    return "Pw1!" + secrets.token_urlsafe(12)


def random_org_name() -> str:
    return f"Agency {secrets.token_hex(4)}"


@pytest_asyncio.fixture
async def api(db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """The app on the rolled-back test session, with the sign-in rate limits reset."""
    from app.api.routes import auth as auth_routes
    from app.main import create_app

    auth_routes.login_limiter.reset()
    auth_routes.register_limiter.reset()
    app = create_app()

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client
    auth_routes.login_limiter.reset()
    auth_routes.register_limiter.reset()


@dataclass
class Account:
    """A registered user and the organization they own."""

    email: str
    password: str
    user_id: str
    org_id: str
    access_token: str
    refresh_token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    @property
    def org_headers(self) -> dict[str, str]:
        return {**self.headers, "X-Org-Id": self.org_id}


async def register(client: httpx.AsyncClient, *, industry: str = "travel", org_name: str | None = None) -> Account:
    email, password = random_email(), random_password()
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": "Test User", "org_name": org_name or random_org_name(), "industry": industry},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return Account(email, password, body["user"]["id"], body["organization"]["id"], body["access_token"], body["refresh_token"])
