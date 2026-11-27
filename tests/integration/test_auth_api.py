"""Register, login, refresh, logout, /me and the organization routes, against the rolled-back test database."""

import secrets
import uuid
from datetime import timedelta

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.database.models import ApiKey, AuditLog, Membership, Organization, User
from tests.auth_helpers import Account, api, random_email, random_org_name, random_password, register  # noqa: F401

SENSITIVE = ("hashed_password", "password_hash", "key_hash")


# ------------------------------------------------------------------ register
async def test_register_creates_user_organization_and_owner_membership(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    email, password, org_name = random_email(), random_password(), random_org_name()
    r = await api.post("/api/v1/auth/register", json={"email": email, "password": password, "full_name": " Sarra B ", "org_name": org_name})
    assert r.status_code == 201
    body = r.json()
    assert body["token_type"] == "bearer" and body["access_token"] and body["refresh_token"]
    assert body["user"]["email"] == email and body["user"]["full_name"] == "Sarra B"
    assert body["organization"]["name"] == org_name and body["organization"]["industry"] == "travel"
    assert body["organization"]["plan"] == "starter" and body["organization"]["status"] == "active"
    user = (await db_session.execute(select(User).where(User.email == email))).scalar_one()
    membership = (await db_session.execute(select(Membership).where(Membership.user_id == user.id))).scalar_one()
    assert str(membership.organization_id) == body["organization"]["id"] and membership.role == "owner"
    assert user.hashed_password != password and security.verify_password(password, user.hashed_password)


async def test_register_never_returns_a_password_hash(api: httpx.AsyncClient) -> None:
    body = (await api.post("/api/v1/auth/register", json={"email": random_email(), "password": random_password(), "org_name": random_org_name()})).text
    assert not any(name in body for name in SENSITIVE) and "$2b$" not in body


async def test_register_duplicate_email_is_409_even_with_other_case(api: httpx.AsyncClient) -> None:
    first = await register(api)
    for variant in (first.email, first.email.upper()):
        r = await api.post("/api/v1/auth/register", json={"email": variant, "password": random_password(), "org_name": random_org_name()})
        assert r.status_code == 409


async def test_register_validates_the_input(api: httpx.AsyncClient) -> None:
    good = {"email": random_email(), "password": random_password(), "org_name": random_org_name()}
    assert (await api.post("/api/v1/auth/register", json={**good, "password": "short"})).status_code == 422
    assert (await api.post("/api/v1/auth/register", json={**good, "email": "not-an-email"})).status_code == 422
    assert (await api.post("/api/v1/auth/register", json={**good, "industry": "banking"})).status_code == 422
    assert (await api.post("/api/v1/auth/register", json={**good, "org_name": " "})).status_code == 422
    assert (await api.post("/api/v1/auth/register", json={**good, "password": "x" * 73})).status_code == 422  # bcrypt's 72-byte limit
    assert (await api.post("/api/v1/auth/register", json={k: v for k, v in good.items() if k != "org_name"})).status_code == 422


async def test_two_organizations_with_the_same_name_get_different_slugs(api: httpx.AsyncClient) -> None:
    name = random_org_name()
    first, second = await register(api, org_name=name), await register(api, org_name=name)
    slugs = {(await api.get(f"/api/v1/organizations/{a.org_id}", headers=a.headers)).json()["slug"] for a in (first, second)}
    assert len(slugs) == 2


async def test_register_accepts_other_industries(api: httpx.AsyncClient) -> None:
    account = await register(api, industry="medical")
    assert (await api.get(f"/api/v1/organizations/{account.org_id}", headers=account.headers)).json()["industry"] == "medical"


# ------------------------------------------------------------------ login
async def test_login_with_correct_credentials_returns_tokens_and_organizations(api: httpx.AsyncClient) -> None:
    account = await register(api)
    r = await api.post("/api/v1/auth/login", json={"email": account.email, "password": account.password})
    assert r.status_code == 200
    body = r.json()
    assert body["access_token"] and body["refresh_token"] and body["user"]["email"] == account.email
    assert [(m["organization"]["id"], m["role"]) for m in body["organization"]] == [(account.org_id, "owner")]
    assert not any(name in r.text for name in SENSITIVE)


async def test_login_is_case_insensitive_on_the_email_and_records_the_time(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    account = await register(api)
    user = await db_session.get(User, uuid.UUID(account.user_id))
    user.last_login_at = None
    await db_session.flush()
    r = await api.post("/api/v1/auth/login", json={"email": account.email.upper(), "password": account.password})
    assert r.status_code == 200
    await db_session.refresh(user)
    assert user.last_login_at is not None


async def test_login_with_the_wrong_password_is_401(api: httpx.AsyncClient) -> None:
    account = await register(api)
    r = await api.post("/api/v1/auth/login", json={"email": account.email, "password": random_password()})
    assert r.status_code == 401 and r.json()["detail"] == "Invalid email or password"


async def test_login_cannot_tell_an_unknown_email_from_a_wrong_password(api: httpx.AsyncClient) -> None:
    account = await register(api)
    unknown = await api.post("/api/v1/auth/login", json={"email": random_email(), "password": random_password()})
    wrong = await api.post("/api/v1/auth/login", json={"email": account.email, "password": random_password()})
    assert unknown.status_code == wrong.status_code == 401 and unknown.json() == wrong.json()


async def test_a_deactivated_user_cannot_log_in_or_use_a_token(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    account = await register(api)
    (await db_session.get(User, uuid.UUID(account.user_id))).is_active = False
    await db_session.flush()
    assert (await api.post("/api/v1/auth/login", json={"email": account.email, "password": account.password})).status_code == 401
    assert (await api.get("/api/v1/auth/me", headers=account.headers)).status_code == 401


async def test_repeated_wrong_passwords_are_rate_limited(api: httpx.AsyncClient) -> None:
    account = await register(api)
    statuses = [(await api.post("/api/v1/auth/login", json={"email": account.email, "password": random_password()})).status_code for _ in range(12)]
    assert statuses[:10] == [401] * 10 and statuses[10:] == [429, 429]


# ------------------------------------------------------------------ /me
async def test_me_with_a_valid_token_returns_the_user_and_memberships(api: httpx.AsyncClient) -> None:
    account = await register(api)
    r = await api.get("/api/v1/auth/me", headers=account.headers)
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["id"] == account.user_id and body["user"]["email"] == account.email
    assert [(m["organization"]["id"], m["role"]) for m in body["memberships"]] == [(account.org_id, "owner")]
    assert not any(name in r.text for name in SENSITIVE)


async def test_me_without_a_token_is_401(api: httpx.AsyncClient) -> None:
    r = await api.get("/api/v1/auth/me")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


async def test_me_with_an_expired_token_is_401(api: httpx.AsyncClient) -> None:
    account = await register(api)
    expired = security.create_access_token({"sub": account.user_id}, expires_delta=timedelta(seconds=-1))
    assert (await api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"})).status_code == 401


async def test_me_with_garbage_or_a_refresh_token_is_401(api: httpx.AsyncClient) -> None:
    account = await register(api)
    for token in (secrets.token_urlsafe(30), account.refresh_token):  # a refresh token is not an access token
        assert (await api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})).status_code == 401


async def test_me_with_a_token_for_a_user_that_does_not_exist_is_401(api: httpx.AsyncClient) -> None:
    ghost = security.create_access_token({"sub": str(uuid.uuid4())})
    assert (await api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {ghost}"})).status_code == 401


# ------------------------------------------------------------------ refresh and logout
async def test_refresh_returns_a_working_access_token(api: httpx.AsyncClient) -> None:
    account = await register(api)
    r = await api.post("/api/v1/auth/refresh", json={"refresh_token": account.refresh_token})
    assert r.status_code == 200 and r.json()["access_token"]
    assert (await api.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})).status_code == 200


async def test_refresh_with_an_invalid_token_is_401(api: httpx.AsyncClient) -> None:
    account = await register(api)
    for token in (secrets.token_urlsafe(30), account.access_token):  # an access token cannot refresh
        assert (await api.post("/api/v1/auth/refresh", json={"refresh_token": token})).status_code == 401
    expired = security.create_refresh_token({"sub": account.user_id}).replace("a", "b", 1)
    assert (await api.post("/api/v1/auth/refresh", json={"refresh_token": expired})).status_code == 401


async def test_logout_answers_200(api: httpx.AsyncClient) -> None:
    account = await register(api)
    assert (await api.post("/api/v1/auth/logout", headers=account.headers)).status_code == 200
    assert (await api.post("/api/v1/auth/logout")).status_code == 200  # stateless for now


# ------------------------------------------------------------------ audit trail
async def test_register_and_login_are_audited_without_secrets(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    account = await register(api)
    await api.post("/api/v1/auth/login", json={"email": account.email, "password": account.password})
    rows = (await db_session.execute(select(AuditLog).where(AuditLog.user_id == uuid.UUID(account.user_id)))).scalars().all()
    assert {r.action for r in rows} == {"auth.registered", "auth.login"}
    assert all(account.password not in str(r.payload) and account.access_token not in str(r.payload) for r in rows)


# ------------------------------------------------------------------ organizations
async def test_create_another_organization(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    account = await register(api)
    r = await api.post("/api/v1/organizations", headers=account.headers, json={"name": random_org_name(), "industry": "realestate"})
    assert r.status_code == 201 and r.json()["role"] == "owner" and r.json()["organization"]["industry"] == "realestate"
    me = (await api.get("/api/v1/auth/me", headers=account.headers)).json()
    assert len(me["memberships"]) == 2
    assert (await api.post("/api/v1/organizations", json={"name": random_org_name()})).status_code == 401


async def test_read_update_and_list_members(api: httpx.AsyncClient) -> None:
    account = await register(api)
    path = f"/api/v1/organizations/{account.org_id}"
    assert (await api.get(path, headers=account.headers)).json()["id"] == account.org_id
    new_name = random_org_name()
    r = await api.patch(path, headers=account.headers, json={"name": new_name, "industry": "medical", "settings": {"greeting": "hello"}})
    assert r.status_code == 200 and (r.json()["name"], r.json()["industry"], r.json()["settings"]) == (new_name, "medical", {"greeting": "hello"})
    members = (await api.get(f"{path}/members", headers=account.headers)).json()
    assert [(m["email"], m["role"]) for m in members] == [(account.email, "owner")]
    assert not any(name in str(members) for name in SENSITIVE)
    assert (await api.patch(path, headers=account.headers, json={"industry": "banking"})).status_code == 422


async def test_api_key_lifecycle(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    account = await register(api)
    path = f"/api/v1/organizations/{account.org_id}/api-keys"
    created = await api.post(path, headers=account.headers, json={"name": "Website widget"})
    assert created.status_code == 201
    key = created.json()
    assert key["key"].startswith("rihla_live_") and len(key["key"]) == 43 and key["display"] == f"rihla_live_{key['key_prefix']}..."
    stored = (await db_session.execute(select(ApiKey).where(ApiKey.id == uuid.UUID(key["id"])))).scalar_one()
    assert stored.key_hash == security.hash_api_key(key["key"]) and key["key"] not in stored.key_hash  # only the hash is stored

    listed = await api.get(path, headers=account.headers)
    assert listed.status_code == 200 and key["key"] not in listed.text and "key_hash" not in listed.text
    assert [(k["name"], k["is_active"]) for k in listed.json()] == [("Website widget", True)]

    revoked = await api.delete(f"{path}/{key['id']}", headers=account.headers)
    assert revoked.status_code == 200 and revoked.json()["is_active"] is False
    assert (await api.delete(f"{path}/{uuid.uuid4()}", headers=account.headers)).status_code == 404
    actions = {r.action for r in (await db_session.execute(select(AuditLog).where(AuditLog.organization_id == uuid.UUID(account.org_id)))).scalars()}
    assert {"api_key.created", "api_key.revoked"} <= actions


async def test_only_admins_and_owners_manage_keys_and_settings(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, viewer = await register(api), await register(api)
    db_session.add(Membership(organization_id=uuid.UUID(owner.org_id), user_id=uuid.UUID(viewer.user_id), role="viewer"))
    await db_session.flush()
    path = f"/api/v1/organizations/{owner.org_id}"
    assert (await api.get(path, headers=viewer.headers)).status_code == 200  # any member can read
    assert (await api.get(f"{path}/members", headers=viewer.headers)).status_code == 200
    assert (await api.post(f"{path}/api-keys", headers=viewer.headers, json={"name": "x"})).status_code == 403
    assert (await api.get(f"{path}/api-keys", headers=viewer.headers)).status_code == 403
    assert (await api.patch(path, headers=viewer.headers, json={"name": random_org_name()})).status_code == 403
    assert (await api.post(f"{path}/api-keys", headers=owner.headers, json={"name": "ok"})).status_code == 201


async def test_a_non_member_gets_403_on_every_organization_route(api: httpx.AsyncClient) -> None:
    owner, outsider = await register(api), await register(api)
    path = f"/api/v1/organizations/{owner.org_id}"
    for method, url, body in (("GET", path, None), ("PATCH", path, {"name": "Hijacked"}), ("GET", f"{path}/members", None),
                              ("POST", f"{path}/api-keys", {"name": "x"}), ("GET", f"{path}/api-keys", None),
                              ("DELETE", f"{path}/api-keys/{uuid.uuid4()}", None)):
        r = await api.request(method, url, headers=outsider.headers, json=body)
        assert r.status_code == 403, (method, url)


async def test_organization_routes_require_a_token(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    account = await register(api)
    assert (await api.get(f"/api/v1/organizations/{account.org_id}")).status_code == 401
    organizations = (await db_session.execute(select(func.count()).select_from(Organization))).scalar_one()
    assert organizations >= 2  # the demo organization plus the one just registered
