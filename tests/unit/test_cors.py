"""CORS: the Next.js dev server and Vercel deployments may call the API; other sites may not."""

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


def preflight(origin: str) -> str | None:
    response = TestClient(create_app()).options(
        "/api/v1/chat",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"},
    )
    return response.headers.get("access-control-allow-origin")


@pytest.mark.parametrize("origin", ["http://localhost:3000", "https://rihla.vercel.app", "https://rihla-git-main-ahmed.vercel.app"])
def test_allowed_origins(origin: str) -> None:
    assert preflight(origin) == origin


@pytest.mark.parametrize("origin", ["https://evil.example.com", "https://vercel.app.evil.com", "http://rihla.vercel.app"])
def test_other_origins_are_refused(origin: str) -> None:
    assert preflight(origin) is None
