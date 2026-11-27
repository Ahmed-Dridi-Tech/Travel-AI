"""The agent routes: roles, versions, publishing, the active version and tenant isolation."""

import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import TOOL_REGISTRY
from app.database.models import AuditLog, Membership
from tests.auth_helpers import Account, api, register  # noqa: F401  (fixture)

CONFIG = {
    "instructions": "You are Dawa, the assistant of a medical clinic. Be warm and brief.",
    "greeting": "Bonjour, ici Dawa.",
    "language_config": {"primary": "fr", "supported": ["fr", "ar", "en"]},
    "tool_config": {"enabled_tools": ["faq", "weather"]},
    "knowledge_base_ids": [],
}


def base(org: str) -> str:
    return f"/api/v1/organizations/{org}/agents"


async def add_member(db: AsyncSession, client: httpx.AsyncClient, org: Account, role: str) -> Account:
    member = await register(client)
    db.add(Membership(organization_id=uuid.UUID(org.org_id), user_id=uuid.UUID(member.user_id), role=role))
    await db.flush()
    return member


async def new_agent(client: httpx.AsyncClient, owner: Account, name: str = "Dawa") -> dict:  # type: ignore[type-arg]
    r = await client.post(base(owner.org_id), headers=owner.headers, json={"name": name, "industry": "medical", "description": "Clinic"})
    assert r.status_code == 201, r.text
    return r.json()


# ------------------------------------------------------------------ agents
async def test_create_and_list_agents(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    assert (agent["name"], agent["industry"], agent["status"], agent["organization_id"]) == ("Dawa", "medical", "draft", owner.org_id)
    assert (agent["version_count"], agent["active_version"]) == (0, None)
    listed = (await api.get(base(owner.org_id), headers=owner.headers)).json()
    assert [a["id"] for a in listed] == [agent["id"]]


async def test_invalid_agents_are_refused(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    for body in ({"name": "", "industry": "travel"}, {"name": "x", "industry": "banking"}, {"industry": "travel"}):
        assert (await api.post(base(owner.org_id), headers=owner.headers, json=body)).status_code == 422


async def test_roles_decide_who_can_create_agents(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer, operator = await add_member(db_session, api, owner, "viewer"), await add_member(db_session, api, owner, "operator")
    assert (await api.post(base(owner.org_id), headers=viewer.headers, json={"name": "A", "industry": "travel"})).status_code == 403
    assert (await api.post(base(owner.org_id), headers=operator.headers, json={"name": "B", "industry": "travel"})).status_code == 201
    assert (await api.get(base(owner.org_id), headers=viewer.headers)).status_code == 200  # any member may read


async def test_the_routes_need_a_token(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    assert (await api.get(base(owner.org_id))).status_code == 401
    assert (await api.post(base(owner.org_id), json={"name": "A"})).status_code == 401


# ------------------------------------------------------------------ versions
async def test_versions_are_created_as_numbered_drafts(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    first = await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers, json=CONFIG)
    second = await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers, json={**CONFIG, "greeting": "Salam"})
    assert first.status_code == second.status_code == 201
    assert (first.json()["version_number"], second.json()["version_number"]) == (1, 2)
    assert first.json()["published_at"] is None and first.json()["is_published"] is False and first.json()["tool_config"] == CONFIG["tool_config"]
    listed = (await api.get(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers)).json()
    assert [v["version_number"] for v in listed] == [2, 1]  # newest first
    assert (await api.get(base(owner.org_id), headers=owner.headers)).json()[0]["version_count"] == 2


async def test_an_invalid_version_is_refused(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    url = f"{base(owner.org_id)}/{agent['id']}/versions"
    for bad in ({"tool_config": {"enabled_tools": ["teleport"]}}, {"language_config": {"primary": "de"}}, {"instructions": ""},
                {"memory_config": {"turns": 50}}, {"knowledge_base_ids": [str(uuid.uuid4())]}):
        assert (await api.post(url, headers=owner.headers, json={**CONFIG, **bad})).status_code == 422, bad
    assert (await api.get(url, headers=owner.headers)).json() == []


async def test_a_viewer_cannot_create_versions(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer = await add_member(db_session, api, owner, "viewer")
    agent = await new_agent(api, owner)
    assert (await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=viewer.headers, json=CONFIG)).status_code == 403


# ------------------------------------------------------------------ publishing
async def test_publishing_makes_the_version_live(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    version = (await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers, json=CONFIG)).json()
    assert (await api.get(f"{base(owner.org_id)}/{agent['id']}/versions/active", headers=owner.headers)).status_code == 404  # drafts are not live
    r = await api.post(f"{base(owner.org_id)}/{agent['id']}/versions/{version['id']}/publish", headers=owner.headers)
    assert r.status_code == 200 and r.json()["published_at"] and r.json()["is_published"] and r.json()["published_by"] == owner.user_id
    active = (await api.get(f"{base(owner.org_id)}/{agent['id']}/versions/active", headers=owner.headers)).json()
    assert active["id"] == version["id"] and active["instructions"] == CONFIG["instructions"]
    listed = (await api.get(base(owner.org_id), headers=owner.headers)).json()[0]
    assert (listed["status"], listed["active_version"]) == ("active", 1)
    audit = (await db_session.execute(select(AuditLog).where(AuditLog.action == "agent.version.published", AuditLog.organization_id == uuid.UUID(owner.org_id)))).scalar_one()
    assert str(audit.user_id) == owner.user_id


async def test_only_admins_and_owners_publish(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator, admin = await add_member(db_session, api, owner, "operator"), await add_member(db_session, api, owner, "admin")
    agent = await new_agent(api, owner)
    version = (await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=operator.headers, json=CONFIG)).json()
    url = f"{base(owner.org_id)}/{agent['id']}/versions/{version['id']}/publish"
    assert (await api.post(url, headers=operator.headers)).status_code == 403
    assert (await api.post(url, headers=admin.headers)).status_code == 200


async def test_a_version_cannot_be_published_twice(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    version = (await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers, json=CONFIG)).json()
    url = f"{base(owner.org_id)}/{agent['id']}/versions/{version['id']}/publish"
    first = (await api.post(url, headers=owner.headers)).json()
    assert (await api.post(url, headers=owner.headers)).status_code == 409
    assert (await api.get(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers)).json()[0]["published_at"] == first["published_at"]


async def test_the_active_version_is_the_latest_published(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    url = f"{base(owner.org_id)}/{agent['id']}/versions"
    ids = [(await api.post(url, headers=owner.headers, json={**CONFIG, "greeting": f"v{i}"})).json()["id"] for i in range(3)]
    await api.post(f"{url}/{ids[0]}/publish", headers=owner.headers)
    await api.post(f"{url}/{ids[1]}/publish", headers=owner.headers)
    assert (await api.get(f"{url}/active", headers=owner.headers)).json()["greeting"] == "v1"  # v3 is still a draft


# ------------------------------------------------------------------ tenant isolation
async def test_a_non_member_cannot_touch_another_organizations_agents(api: httpx.AsyncClient) -> None:
    owner, outsider = await register(api), await register(api)
    agent = await new_agent(api, owner)
    version = (await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers, json=CONFIG)).json()
    path = base(owner.org_id)
    for method, url, body in (
        ("GET", path, None), ("POST", path, {"name": "x", "industry": "travel"}), ("GET", f"{path}/{agent['id']}/versions", None),
        ("POST", f"{path}/{agent['id']}/versions", CONFIG), ("GET", f"{path}/{agent['id']}/versions/active", None),
        ("POST", f"{path}/{agent['id']}/versions/{version['id']}/publish", None), ("GET", f"/api/v1/organizations/{owner.org_id}/tools", None),
    ):
        r = await api.request(method, url, headers=outsider.headers, json=body)
        assert r.status_code == 403, (method, url)  # not a member of that organization
    assert (await api.get(f"{path}/{agent['id']}/versions/active", headers=owner.headers)).status_code == 404  # and nothing was published


async def test_foreign_ids_inside_my_own_organization_are_404(api: httpx.AsyncClient) -> None:
    owner, other = await register(api), await register(api)
    agent = await new_agent(api, owner)
    version = (await api.post(f"{base(owner.org_id)}/{agent['id']}/versions", headers=owner.headers, json=CONFIG)).json()
    mine = base(other.org_id)  # I am a member of this one, but the ids are the other organization's
    assert (await api.get(f"{mine}/{agent['id']}/versions", headers=other.headers)).status_code == 404
    assert (await api.post(f"{mine}/{agent['id']}/versions", headers=other.headers, json=CONFIG)).status_code == 404
    assert (await api.get(f"{mine}/{agent['id']}/versions/active", headers=other.headers)).status_code == 404
    assert (await api.post(f"{mine}/{agent['id']}/versions/{version['id']}/publish", headers=other.headers)).status_code == 404
    assert (await api.get(mine, headers=other.headers)).json() == []
    mine_agent = await new_agent(api, other, "Mine")
    assert (await api.post(f"{mine}/{mine_agent['id']}/versions/{version['id']}/publish", headers=other.headers)).status_code == 404  # right agent, foreign version


# ------------------------------------------------------------------ the tool catalogue
async def test_the_tool_catalogue_is_listed_for_any_member(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer = await add_member(db_session, api, owner, "viewer")
    r = await api.get(f"/api/v1/organizations/{owner.org_id}/tools", headers=viewer.headers)
    assert r.status_code == 200
    tools = {t["name"]: t for t in r.json()}
    assert set(tools) == set(TOOL_REGISTRY) and tools["create_inquiry"]["side_effect"] == "write" and tools["weather"]["timeout_seconds"] == 10
    assert all(t["description"] and t["input_schema"] for t in tools.values())
    assert (await api.get(f"/api/v1/organizations/{owner.org_id}/tools")).status_code == 401
