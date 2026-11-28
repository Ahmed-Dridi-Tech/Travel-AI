"""Phase 6: the workflow graph validator and the draft / publish routes behind the visual builder, usage metering, plan limits (reported,
not enforced), and SLA alerting.

No network and no real model: the language model is the mock, WhatsApp goes through a spy provider, and every database change is rolled back."""

import copy
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.prompts import PAUSED_MESSAGES
from app.api.routes.chat import get_orchestrator
from app.database.models import (
    Agent,
    AuditLog,
    ConversationPriorityEnum,
    ConversationStatusEnum,
    Membership,
    Organization,
    OutboxEvent,
    UsageEvent,
    UsageSummary,
    WorkflowDefinition,
)
from app.database.models.base import utcnow
from app.services import billing_service, conversation_service as svc, sla_service
from app.services import workflow_engine as engine
from app.services.billing_service import PLAN_LIMITS, BillingService
from app.services.sla_service import SLA_HOURS, SLAService
from app.services.usage_service import UsageService
from app.services.workflow_graph import INQUIRY_APPROVAL_GRAPH
from app.services.workflow_validator import MAX_NODES, WorkflowValidationError, require_valid_workflow, validate_workflow_dag
from app.workers.outbox_processor import OutboxProcessor
from tests.auth_helpers import api, register  # noqa: F401  (fixture)
from tests.integration.test_agent_api import add_member
from tests.knowledge_helpers import new_org
from tests.test_phase3 import GRAPH_DELAY, GRAPH_END, GRAPH_VIP, DEFINITION_BODY, factory_for, wf, world  # noqa: F401  (fixture)
from tests.test_phase4 import Shop, new_user, shop  # noqa: F401  (fixture)
from tests.test_phase5 import SpyProvider, add_whatsapp_event, paused_chat, real_orchestrator, set_env
from tests.unit.test_hotel_flow import needs_models


# ------------------------------------------------------------------ graphs the validator is shown
def node(node_id: str, kind: str, **fields: Any) -> dict[str, Any]:
    return {"id": node_id, "type": kind, **fields}


def graph(*nodes: dict[str, Any], **top: Any) -> dict[str, Any]:
    """A definition in the shape the visual builder saves: a node list, plus a start_node."""
    return {"start_node": nodes[0]["id"], "nodes": list(nodes), **top}


def linear() -> dict[str, Any]:
    return graph(
        node("t", "trigger", next="a"),
        node("a", "action", action="send_whatsapp", params={"template": "reminder"}, next="e"),
        node("e", "end"),
    )


def branching() -> dict[str, Any]:
    return graph(
        node("t", "trigger", next="c"),
        node("c", "condition", expression={"path": "context.customer_tier", "op": "eq", "value": "vip"}, on_true="a", on_false="h"),
        node("a", "action", action="update_inquiry_status", params={"status": "approved"}, next="e"),
        node("h", "human_approval", timeout_hours=48, on_approved="e", on_rejected="e"),
        node("e", "end"),
    )


def mentions(errors: list[str], *needles: str) -> bool:
    return any(all(n in error for n in needles) for error in errors)


# ================================================================== the graph validator
def test_a_linear_graph_is_valid() -> None:
    assert validate_workflow_dag(linear()) == []


def test_a_branching_graph_with_a_condition_and_an_approval_is_valid() -> None:
    assert validate_workflow_dag(branching()) == []


@pytest.mark.parametrize("definition", [GRAPH_END, GRAPH_VIP, GRAPH_DELAY, INQUIRY_APPROVAL_GRAPH])
def test_the_graphs_the_engine_already_runs_are_valid(definition: dict[str, Any]) -> None:
    assert validate_workflow_dag(definition) == []  # both shapes: a node list, and nodes keyed by id with the longer key names


def test_the_start_node_may_be_left_out_and_is_then_the_trigger() -> None:
    definition = linear()
    del definition["start_node"]
    assert validate_workflow_dag(definition) == []


def test_a_calendar_event_action_is_a_valid_node() -> None:
    definition = graph(node("t", "trigger", next="k"), node("k", "action", action="create_calendar_event", params={"title": "RDV"}, next="e"), node("e", "end"))
    assert validate_workflow_dag(definition) == []


@pytest.mark.parametrize("definition", [None, [], "nodes", {}, {"start_node": "t"}, {"nodes": []}, {"nodes": "t"}, {"nodes": {}}])
def test_a_definition_without_nodes_is_refused(definition: Any) -> None:
    assert validate_workflow_dag(definition) == ["The workflow needs at least one node"]


def test_a_start_node_that_is_not_a_node_is_an_error() -> None:
    definition = {**linear(), "start_node": "ghost"}
    assert mentions(validate_workflow_dag(definition), "start_node", "ghost")


def test_a_condition_without_a_true_branch_is_an_error() -> None:
    definition = branching()
    del definition["nodes"][1]["on_true"]
    assert mentions(validate_workflow_dag(definition), "condition node 'c'", "on_true")


def test_a_condition_without_a_false_branch_is_an_error() -> None:
    definition = branching()
    del definition["nodes"][1]["on_false"]
    assert mentions(validate_workflow_dag(definition), "condition node 'c'", "on_false")


def test_the_keyed_shape_is_checked_too() -> None:
    definition = {"start_node": "t", "nodes": {"t": {"type": "trigger", "next_node": "c"}, "c": {"type": "condition", "condition_expr": "context.x == 1", "true_node": "e"}, "e": {"type": "end"}}}
    assert mentions(validate_workflow_dag(definition), "condition node 'c'", "on_false")


def test_an_edge_to_a_missing_node_is_an_error() -> None:
    definition = linear()
    definition["nodes"][0]["next"] = "nowhere"
    assert mentions(validate_workflow_dag(definition), "trigger node 't'", "nowhere", "not a node")


def test_a_node_without_its_next_node_is_an_error() -> None:
    definition = linear()
    del definition["nodes"][1]["next"]
    assert mentions(validate_workflow_dag(definition), "action node 'a'", "'next'")


def test_a_loop_is_an_error_and_names_its_path() -> None:
    definition = graph(node("t", "trigger", next="a"), node("a", "action", action="create_task", next="b"), node("b", "action", action="create_task", next="a"), node("e", "end"))
    errors = validate_workflow_dag(definition)
    assert mentions(errors, "loops back", "a → b → a")
    assert mentions(errors, "'e' can never run")


def test_an_action_that_leads_back_to_itself_is_a_loop() -> None:
    definition = graph(node("t", "trigger", next="a"), node("a", "action", action="create_task", next="a"), node("e", "end"))
    assert mentions(validate_workflow_dag(definition), "loops back", "a → a")


def test_a_loop_through_a_branch_is_found() -> None:
    definition = branching()
    definition["nodes"][3]["on_rejected"] = "t"  # a rejected request starts over
    assert mentions(validate_workflow_dag(definition), "loops back", "t")


def test_a_node_nothing_leads_to_is_an_error() -> None:
    definition = linear()
    definition["nodes"].append(node("orphan", "action", action="create_task", next="e"))
    errors = validate_workflow_dag(definition)
    assert errors == ["Node 'orphan' can never run: nothing leads to it from the start"]


def test_a_graph_without_a_reachable_end_is_an_error() -> None:
    definition = graph(node("t", "trigger", next="a"), node("a", "action", action="create_task", next="b"), node("b", "action", action="create_task", next="a"))
    errors = validate_workflow_dag(definition)
    assert "No end node can be reached from the start" in errors and mentions(errors, "loops back")


def test_an_end_the_start_cannot_reach_does_not_count() -> None:
    definition = graph(node("t", "trigger", next="a"), node("a", "action", action="create_task", next="a"), node("e", "end"))
    errors = validate_workflow_dag(definition)
    assert "No end node can be reached from the start" in errors and mentions(errors, "'e' can never run")


def test_an_action_without_an_action_type_is_an_error() -> None:
    definition = linear()
    del definition["nodes"][1]["action"]
    assert mentions(validate_workflow_dag(definition), "action node 'a'", "no action_type")


def test_an_action_of_the_keyed_shape_without_action_type_is_an_error() -> None:
    definition = {"nodes": {"t": {"type": "trigger", "next_node": "a"}, "a": {"type": "action", "next_node": "e"}, "e": {"type": "end"}}}
    assert mentions(validate_workflow_dag(definition), "action node 'a'", "no action_type")


def test_an_unknown_action_is_an_error_that_lists_the_known_ones() -> None:
    definition = linear()
    definition["nodes"][1]["action"] = "launch_rocket"
    errors = validate_workflow_dag(definition)
    assert mentions(errors, "launch_rocket", "not a known action", "send_whatsapp", "create_calendar_event")


def test_the_config_of_an_action_must_be_an_object() -> None:
    definition = linear()
    definition["nodes"][1]["params"] = "not json"
    assert mentions(validate_workflow_dag(definition), "action node 'a'", "JSON object")


@pytest.mark.parametrize("params", [{"seconds": 0}, {}, {"seconds": -5}, {"seconds": "soon"}, {"minutes": 0, "hours": 0}, None])
def test_a_delay_that_does_not_wait_is_an_error(params: Any) -> None:
    definition = graph(node("t", "trigger", next="d"), node("d", "delay", params=params, next="e"), node("e", "end"))
    assert mentions(validate_workflow_dag(definition), "delay node 'd'", "longer than 0")


@pytest.mark.parametrize("params", [{"seconds": 1}, {"minutes": 5}, {"hours": 0.5}, {"seconds": 30, "minutes": 1}])
def test_a_delay_that_waits_is_valid(params: dict[str, Any]) -> None:
    assert validate_workflow_dag(graph(node("t", "trigger", next="d"), node("d", "delay", params=params, next="e"), node("e", "end"))) == []


def test_a_delay_written_as_delay_seconds_in_the_keyed_shape() -> None:
    assert validate_workflow_dag(GRAPH_DELAY) == []
    broken = copy.deepcopy(GRAPH_DELAY)
    broken["nodes"]["wait"]["delay_seconds"] = 0
    assert mentions(validate_workflow_dag(broken), "delay node 'wait'", "longer than 0")


@pytest.mark.parametrize("hours", [0, -1, "soon", True])
def test_an_approval_timeout_must_be_a_positive_number(hours: Any) -> None:
    definition = branching()
    definition["nodes"][3]["timeout_hours"] = hours
    assert mentions(validate_workflow_dag(definition), "approval node 'h'", "timeout_hours")


def test_an_approval_needs_both_decisions() -> None:
    definition = branching()
    del definition["nodes"][3]["on_rejected"]
    assert mentions(validate_workflow_dag(definition), "human_approval node 'h'", "on_rejected")


def test_an_approval_without_a_timeout_is_valid() -> None:
    definition = branching()
    del definition["nodes"][3]["timeout_hours"]
    assert validate_workflow_dag(definition) == []


def test_a_condition_needs_something_to_test() -> None:
    definition = branching()
    del definition["nodes"][1]["expression"]
    assert mentions(validate_workflow_dag(definition), "condition node 'c'", "no condition")


def test_a_condition_may_be_an_expression_string() -> None:
    definition = branching()
    definition["nodes"][1]["expression"] = "context.customer_tier == 'vip'"
    assert validate_workflow_dag(definition) == []


def test_two_nodes_with_one_id_are_an_error() -> None:
    definition = linear()
    definition["nodes"].append(node("e", "end"))
    assert validate_workflow_dag(definition) == ["Two nodes are called 'e'"]


def test_an_unknown_node_type_is_an_error_that_lists_the_types() -> None:
    definition = linear()
    definition["nodes"][1]["type"] = "teleport"
    errors = validate_workflow_dag(definition)
    assert len(errors) == 1 and "teleport" in errors[0] and "trigger, condition, action, human_approval, delay, end" in errors[0]


def test_a_node_without_an_id_is_an_error() -> None:
    assert validate_workflow_dag({"nodes": [{"type": "trigger"}, "oops"]}) == ["Node 1 has no id", "Node 2 has no id"]


def test_there_must_be_exactly_one_trigger() -> None:
    none = graph(node("a", "action", action="create_task", next="e"), node("e", "end"))
    assert "The workflow needs exactly one trigger node" in validate_workflow_dag(none)
    two = linear()
    two["nodes"].insert(1, node("t2", "trigger", next="a"))
    assert any("exactly one trigger" in e and "(it has 2)" in e for e in validate_workflow_dag(two))


def test_every_problem_is_reported_at_once() -> None:
    definition = graph(
        node("t", "trigger", next="a"),
        node("a", "action", next="d"),
        node("d", "delay", params={"seconds": 0}, next="e"),
        node("c", "condition", expression="x", on_true="e"),
        node("e", "end"),
    )
    errors = validate_workflow_dag(definition)
    assert len(errors) == 3 and mentions(errors, "no action_type") and mentions(errors, "delay node 'd'") and mentions(errors, "condition node 'c'", "on_false")


def chain_of(actions: int) -> dict[str, Any]:
    """trigger -> `actions` actions in a row -> end."""
    nodes = [node("t", "trigger", next="n0")]
    nodes += [node(f"n{i}", "action", action="create_task", next=f"n{i + 1}" if i < actions - 1 else "e") for i in range(actions)]
    return graph(*nodes, node("e", "end"))


def test_a_graph_of_ninety_nodes_is_valid_and_a_huge_one_is_refused() -> None:
    assert validate_workflow_dag(chain_of(88)) == []  # 88 actions + trigger + end = 90 nodes
    huge = chain_of(MAX_NODES)
    assert validate_workflow_dag(huge) == [f"The workflow has {len(huge['nodes'])} nodes; at most {MAX_NODES} are allowed"]


def test_a_very_long_chain_does_not_hit_the_recursion_limit() -> None:
    assert validate_workflow_dag(chain_of(MAX_NODES - 2)) == []


def test_the_validator_only_reads_the_definition() -> None:
    """Text that looks like code is data: it is never evaluated, and the definition is left exactly as it was."""
    definition = branching()
    definition["nodes"][1]["expression"] = "__import__('os').system('echo pwned')"
    definition["nodes"][2]["params"] = {"status": "approved", "note": "exec('1/0')", "eval": "open('/etc/passwd')"}
    before = copy.deepcopy(definition)
    assert validate_workflow_dag(definition) == []
    assert definition == before


def test_require_valid_workflow_raises_with_every_error() -> None:
    require_valid_workflow(linear())  # nothing to say
    broken = linear()
    broken["nodes"][1]["action"] = "launch_rocket"
    broken["nodes"][0]["next"] = "ghost"
    with pytest.raises(WorkflowValidationError) as caught:
        require_valid_workflow(broken)
    assert len(caught.value.errors) == 2 and "ghost" in str(caught.value) and "launch_rocket" in str(caught.value)


# ================================================================== the workflow routes the builder uses
def valid_body(name: str = "Builder flow", **extra: Any) -> dict[str, Any]:
    return {"name": name, "trigger_type": "inquiry_created", "definition": linear(), **extra}


async def test_creating_a_workflow_with_a_broken_graph_is_a_422_with_every_error(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    broken = linear()
    broken["nodes"][0]["next"] = "ghost"
    broken["nodes"][1]["action"] = "launch_rocket"
    r = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(definition=broken))
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert isinstance(detail, list) and len(detail) == 2 and mentions(detail, "ghost") and mentions(detail, "launch_rocket")
    assert (await api.get(f"{wf(owner.org_id)}/definitions", headers=owner.headers)).json() == []  # nothing was saved


@pytest.mark.parametrize("bad", ["loop", "orphan", "noend"])
async def test_each_kind_of_broken_graph_is_refused_by_the_route(api: httpx.AsyncClient, bad: str) -> None:
    owner = await register(api)
    definition = linear()
    if bad == "loop":
        definition["nodes"][1]["next"] = "a"
    elif bad == "orphan":
        definition["nodes"].append(node("lost", "end"))
    else:
        definition["nodes"] = [definition["nodes"][0], node("a", "action", action="create_task", next="a")]
    r = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(definition=definition))
    assert r.status_code == 422 and isinstance(r.json()["detail"], list)


async def test_a_valid_graph_is_saved_as_the_builder_wrote_it(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    r = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body())
    assert r.status_code == 201 and r.json()["definition"] == linear() and r.json()["status"] == "active"


async def test_a_workflow_can_be_saved_as_a_draft(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    r = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="draft"))
    assert r.status_code == 201 and r.json()["status"] == "draft"
    # a draft is never triggered
    assert await engine.trigger_workflow(db_session, uuid.UUID(owner.org_id), "inquiry_created", {}, f"k-{uuid.uuid4()}") is None
    assert (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="published"))).status_code == 422


async def test_a_definition_can_be_read_by_id(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    created = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body())).json()
    r = await api.get(f"{wf(owner.org_id)}/definitions/{created['id']}", headers=operator.headers)
    assert r.status_code == 200 and {k: v for k, v in r.json().items() if k != "created_at"} == {k: v for k, v in created.items() if k != "created_at"}
    assert (await api.get(f"{wf(owner.org_id)}/definitions/{uuid.uuid4()}", headers=owner.headers)).status_code == 404


async def test_another_organizations_definition_is_not_there(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    created = (await api.post(f"{wf(a.org_id)}/definitions", headers=a.headers, json=valid_body())).json()
    assert (await api.get(f"{wf(b.org_id)}/definitions/{created['id']}", headers=b.headers)).status_code == 404
    assert (await api.get(f"{wf(a.org_id)}/definitions/{created['id']}", headers=b.headers)).status_code == 403
    body = {k: v for k, v in valid_body().items()}
    assert (await api.put(f"{wf(b.org_id)}/definitions/{created['id']}", headers=b.headers, json=body)).status_code == 404
    assert (await api.post(f"{wf(b.org_id)}/definitions/{created['id']}/publish", headers=b.headers)).status_code == 404


async def test_saving_a_draft_changes_it_in_place(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    draft = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="draft"))).json()
    changed = {**valid_body(), "description": "second pass", "definition": branching()}
    r = await api.put(f"{wf(owner.org_id)}/definitions/{draft['id']}", headers=owner.headers, json=changed)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == draft["id"] and body["status"] == "draft" and body["definition"] == branching() and body["description"] == "second pass"
    assert len((await api.get(f"{wf(owner.org_id)}/definitions", headers=owner.headers)).json()) == 1
    logged = (await db_session.execute(select(AuditLog.action).where(AuditLog.resource_id == draft["id"]))).scalars().all()
    assert "workflow.definition.updated" in logged


async def test_saving_an_active_workflow_makes_a_new_draft_and_leaves_the_live_one_alone(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    live = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body())).json()
    r = await api.put(f"{wf(owner.org_id)}/definitions/{live['id']}", headers=owner.headers, json={**valid_body(), "definition": branching()})
    assert r.status_code == 200
    fresh = r.json()
    assert fresh["id"] != live["id"] and fresh["status"] == "draft" and fresh["version"] == 2 and fresh["name"] == live["name"]
    untouched = (await api.get(f"{wf(owner.org_id)}/definitions/{live['id']}", headers=owner.headers)).json()
    assert untouched["status"] == "active" and untouched["definition"] == linear()  # the runs reading it see what they always saw


async def test_saving_a_broken_graph_is_refused_and_changes_nothing(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    draft = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="draft"))).json()
    broken = linear()
    broken["nodes"][1]["next"] = "a"
    r = await api.put(f"{wf(owner.org_id)}/definitions/{draft['id']}", headers=owner.headers, json={**valid_body(), "definition": broken})
    assert r.status_code == 422 and mentions(r.json()["detail"], "loops back")
    assert (await api.get(f"{wf(owner.org_id)}/definitions/{draft['id']}", headers=owner.headers)).json()["definition"] == linear()


async def test_publishing_makes_a_draft_active_and_archives_the_old_version(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    old = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body())).json()
    draft = (await api.put(f"{wf(owner.org_id)}/definitions/{old['id']}", headers=owner.headers, json={**valid_body(), "definition": branching()})).json()
    r = await api.post(f"{wf(owner.org_id)}/definitions/{draft['id']}/publish", headers=owner.headers)
    assert r.status_code == 200 and r.json()["status"] == "active" and r.json()["id"] == draft["id"]
    statuses = {d["id"]: d["status"] for d in (await api.get(f"{wf(owner.org_id)}/definitions", headers=owner.headers)).json()}
    assert statuses == {old["id"]: "archived", draft["id"]: "active"}
    # and it is the published one that runs
    execution = await engine.trigger_workflow(db_session, uuid.UUID(owner.org_id), "inquiry_created", {}, f"k-{uuid.uuid4()}")
    assert execution is not None and str(execution.workflow_definition_id) == draft["id"]
    logged = (await db_session.execute(select(AuditLog.action).where(AuditLog.resource_id == draft["id"]))).scalars().all()
    assert "workflow.definition.published" in logged


async def test_publishing_leaves_other_workflows_alone(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    other = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body("Another flow"))).json()
    draft = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body("Builder flow", status="draft"))).json()
    await api.post(f"{wf(owner.org_id)}/definitions/{draft['id']}/publish", headers=owner.headers)
    assert (await api.get(f"{wf(owner.org_id)}/definitions/{other['id']}", headers=owner.headers)).json()["status"] == "active"


async def test_publishing_twice_changes_nothing(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    draft = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="draft"))).json()
    assert (await api.post(f"{wf(owner.org_id)}/definitions/{draft['id']}/publish", headers=owner.headers)).status_code == 200
    again = await api.post(f"{wf(owner.org_id)}/definitions/{draft['id']}/publish", headers=owner.headers)
    assert again.status_code == 200 and again.json()["status"] == "active"
    published = (await db_session.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "workflow.definition.published", AuditLog.resource_id == draft["id"]))).scalar_one()
    assert published == 1


async def test_a_stored_graph_that_is_broken_cannot_be_published(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    draft = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="draft"))).json()
    await db_session.execute(text("UPDATE workflow_definitions SET definition = CAST(:d AS jsonb) WHERE id = :id"), {"d": '{"nodes": [{"id": "t", "type": "trigger", "next": "ghost"}]}', "id": draft["id"]})
    r = await api.post(f"{wf(owner.org_id)}/definitions/{draft['id']}/publish", headers=owner.headers)
    assert r.status_code == 422 and mentions(r.json()["detail"], "ghost")
    assert (await api.get(f"{wf(owner.org_id)}/definitions/{draft['id']}", headers=owner.headers)).json()["status"] == "draft"


@pytest.mark.parametrize("role", ["viewer", "operator"])
async def test_saving_and_publishing_need_an_admin(api: httpx.AsyncClient, db_session: AsyncSession, role: str) -> None:
    owner = await register(api)
    member = await add_member(db_session, api, owner, role)
    draft = (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=valid_body(status="draft"))).json()
    assert (await api.put(f"{wf(owner.org_id)}/definitions/{draft['id']}", headers=member.headers, json=valid_body())).status_code == 403
    assert (await api.post(f"{wf(owner.org_id)}/definitions/{draft['id']}/publish", headers=member.headers)).status_code == 403
    assert (await api.put(f"{wf(owner.org_id)}/definitions/{draft['id']}", json=valid_body())).status_code == 401


# ================================================================== usage metering: the service
async def month_of(db: AsyncSession, org_id: uuid.UUID) -> dict[str, int]:
    return await UsageService.get_current_month_summary(db, org_id)


async def events_of(db: AsyncSession, org_id: uuid.UUID, kind: str | None = None) -> list[UsageEvent]:
    stmt = select(UsageEvent).where(UsageEvent.organization_id == org_id).order_by(UsageEvent.recorded_at)
    if kind:
        stmt = stmt.where(UsageEvent.event_type == kind)
    return list((await db.execute(stmt)).scalars().all())


async def test_record_inserts_an_event(shop: Shop) -> None:
    chat = await shop.chat()
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_input", 1200, model="claude-haiku-5-5", conversation_id=chat.id, metadata={"intent": "flight", "tool": "flight_inquiry"})
    (event,) = await events_of(shop.db, shop.org_id)
    assert (event.event_type, event.quantity, event.model, event.conversation_id) == ("llm_tokens_input", 1200, "claude-haiku-5-5", chat.id)
    assert event.extra == {"intent": "flight", "tool": "flight_inquiry"} and event.agent_version_id is None
    assert abs((event.recorded_at - utcnow()).total_seconds()) < 60


async def test_the_first_event_creates_the_months_summary(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "api_call")
    now = datetime.now(timezone.utc)
    (summary,) = (await shop.db.execute(select(UsageSummary).where(UsageSummary.organization_id == shop.org_id))).scalars().all()
    assert (summary.period_year, summary.period_month, summary.event_type, summary.total_quantity) == (now.year, now.month, "api_call", 1)


async def test_the_next_event_adds_to_the_summary(shop: Shop) -> None:
    for quantity in (1, 1, 5):
        await UsageService.record(shop.db, shop.org_id, "api_call", quantity)
    rows = (await shop.db.execute(select(UsageSummary).where(UsageSummary.organization_id == shop.org_id))).scalars().all()
    assert len(rows) == 1 and rows[0].total_quantity == 7
    assert len(await events_of(shop.db, shop.org_id)) == 3  # the log keeps each one


async def test_each_kind_has_its_own_total(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_input", 100)
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_output", 40)
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_input", 20)
    assert await month_of(shop.db, shop.org_id) == {"llm_tokens_input": 120, "llm_tokens_output": 40}


async def test_totals_beyond_32_bits_are_kept(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_input", 2_000_000_000)
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_input", 2_000_000_000)
    assert (await month_of(shop.db, shop.org_id))["llm_tokens_input"] == 4_000_000_000


@pytest.mark.parametrize("quantity", [0, -3])
async def test_nothing_is_recorded_for_a_zero_or_negative_quantity(shop: Shop, quantity: int) -> None:
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_output", quantity)
    assert await events_of(shop.db, shop.org_id) == [] and await month_of(shop.db, shop.org_id) == {}


async def test_record_never_raises_when_the_session_fails() -> None:
    class Broken:
        def begin_nested(self) -> Any:
            raise RuntimeError("the database is down")

        def add(self, *_: Any) -> None:
            raise RuntimeError("the database is down")

    await UsageService.record(Broken(), uuid.uuid4(), "api_call")  # type: ignore[arg-type]  # nothing to assert but that it returns


async def test_record_never_raises_when_the_statement_fails_and_the_session_stays_usable(shop: Shop, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        await UsageService.record(shop.db, uuid.uuid4(), "api_call")  # an organization that does not exist: the foreign key refuses it
    assert "Could not record usage" in caplog.text
    assert (await shop.db.execute(select(1))).scalar_one() == 1  # the caller's transaction was not poisoned
    await UsageService.record(shop.db, shop.org_id, "api_call")
    assert (await month_of(shop.db, shop.org_id)) == {"api_call": 1}


async def test_a_failed_metering_does_not_undo_the_callers_work(shop: Shop) -> None:
    chat = await shop.chat()
    await UsageService.record(shop.db, uuid.uuid4(), "api_call")
    assert await shop.db.get(type(chat), chat.id) is not None


async def test_the_monthly_summary_is_per_organization_and_per_month(shop: Shop) -> None:
    other = await new_org(shop.db)
    await UsageService.record(shop.db, shop.org_id, "api_call", 3)
    await UsageService.record(shop.db, other, "api_call", 50)
    shop.db.add(UsageSummary(organization_id=shop.org_id, period_year=2020, period_month=2, event_type="api_call", total_quantity=999))
    await shop.db.flush()
    assert await UsageService.get_monthly_summary(shop.db, shop.org_id, 2020, 2) == {"api_call": 999}
    assert await UsageService.get_monthly_summary(shop.db, shop.org_id, 2020, 3) == {}
    assert await month_of(shop.db, shop.org_id) == {"api_call": 3}
    assert await month_of(shop.db, other) == {"api_call": 50}


async def test_the_current_month_summary_is_the_current_utc_month(shop: Shop) -> None:
    now = datetime.now(timezone.utc)
    await UsageService.record(shop.db, shop.org_id, "workflow_execution")
    assert await UsageService.get_current_month_summary(shop.db, shop.org_id) == await UsageService.get_monthly_summary(shop.db, shop.org_id, now.year, now.month)


# ================================================================== usage metering: what is counted
@needs_models
async def test_a_chat_turn_records_input_tokens_output_tokens_and_one_api_call(shop: Shop) -> None:
    reply = await real_orchestrator().process("quel temps fait-il à Djerba ?", f"p6-{uuid.uuid4()}", shop.db, org_id=shop.org_id)
    month = await month_of(shop.db, shop.org_id)
    assert month["api_call"] == 1 and month["llm_tokens_input"] > 0 and month["llm_tokens_output"] > 0
    assert month["llm_tokens_input"] + month["llm_tokens_output"] == reply.llm_tokens_used  # the same numbers the response reports
    (tokens,) = await events_of(shop.db, shop.org_id, "llm_tokens_input")
    assert tokens.model and tokens.conversation_id is not None and tokens.extra["intent"] and "tool" in tokens.extra


@needs_models
async def test_each_turn_adds_to_the_totals(shop: Shop) -> None:
    orch, session = real_orchestrator(), f"p6-{uuid.uuid4()}"
    for message in ("quel temps fait-il à Djerba ?", "et à Sousse ?"):
        await orch.process(message, session, shop.db, org_id=shop.org_id)
    assert (await month_of(shop.db, shop.org_id))["api_call"] == 2 and len(await events_of(shop.db, shop.org_id, "api_call")) == 2


@needs_models
async def test_a_reply_that_never_uses_the_model_still_counts_as_a_call_but_adds_no_tokens(shop: Shop) -> None:
    from tests.test_phase5 import ExplodingLLM, agent_version

    reply = await real_orchestrator(ExplodingLLM()).process("J'ai une douleur thoracique", f"p6-{uuid.uuid4()}", shop.db, org_id=shop.org_id, agent_version=agent_version("healthcare", shop.org_id))
    assert reply.llm_tokens_used == 0
    assert await month_of(shop.db, shop.org_id) == {"api_call": 1}


async def test_a_paused_conversation_counts_one_call_and_no_tokens(shop: Shop) -> None:
    from tests.test_phase5 import quiet_orchestrator

    chat, _ = await paused_chat(shop)
    reply = await quiet_orchestrator().process("Allô ?", chat.session_id, shop.db, org_id=shop.org_id)
    assert reply.response_text == PAUSED_MESSAGES["fr"]
    assert await month_of(shop.db, shop.org_id) == {"api_call": 1}


@needs_models
async def test_the_chat_endpoint_records_usage_that_the_usage_route_then_reports(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    app = api._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_orchestrator] = lambda: real_orchestrator()
    try:
        r = await api.post("/api/v1/chat", headers=owner.headers, json={"session_id": f"p6-{uuid.uuid4()}", "message": "quel temps fait-il à Djerba ?"})
    finally:
        app.dependency_overrides.pop(get_orchestrator, None)
    assert r.status_code == 200, r.text
    report = (await api.get(f"/api/v1/organizations/{owner.org_id}/usage", headers=owner.headers)).json()
    assert report["usage"]["api_call"]["used"] == 1
    assert report["usage"]["llm_tokens_input"]["used"] + report["usage"]["llm_tokens_output"]["used"] == r.json()["llm_tokens_used"]


@needs_models
async def test_going_over_the_plan_logs_a_warning_and_the_customer_is_still_answered(shop: Shop, caplog: pytest.LogCaptureFixture) -> None:
    await UsageService.record(shop.db, shop.org_id, "api_call", 5_000)  # the free plan allows 1,000 a month
    with caplog.at_level(logging.WARNING):
        reply = await real_orchestrator().process("quel temps fait-il à Djerba ?", f"p6-{uuid.uuid4()}", shop.db, org_id=shop.org_id)
    assert reply.response_text and (await month_of(shop.db, shop.org_id))["api_call"] == 5_001  # nothing was refused, the call was counted
    assert "limit exceeded for api_call" in caplog.text and "not enforced yet" in caplog.text


async def test_a_delivered_whatsapp_message_is_counted(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: SpyProvider())
    await add_whatsapp_event(shop, phone="+21655123456", template="booking_confirmed", variables={})
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    assert await month_of(shop.db, shop.org_id) == {"whatsapp_message": 1}
    (event,) = await events_of(shop.db, shop.org_id)
    assert event.extra == {"provider": "spy"}


async def test_a_message_that_failed_is_not_counted(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: SpyProvider(error=RuntimeError("refused")))
    await add_whatsapp_event(shop, phone="+21655123456", template="booking_confirmed", variables={})
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    assert await month_of(shop.db, shop.org_id) == {}


async def test_a_workflow_run_is_counted_once(world: Any) -> None:
    await world.start(GRAPH_END, key="p6-once")
    assert (await month_of(world.db, world.org_id)) == {"workflow_execution": 1}
    (event,) = await events_of(world.db, world.org_id)
    assert event.extra == {"trigger": "inquiry_created", "workflow": "Test flow"}
    await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "p6-once")  # the same key: the run that exists, not a second one
    assert (await month_of(world.db, world.org_id)) == {"workflow_execution": 1}


async def test_a_trigger_with_no_workflow_counts_nothing(shop: Shop) -> None:
    assert await engine.trigger_workflow(shop.db, shop.org_id, "inquiry_created", {}, f"k-{uuid.uuid4()}") is None
    assert await month_of(shop.db, shop.org_id) == {}


# ================================================================== usage routes
def usage_url(org: str, tail: str = "") -> str:
    return f"/api/v1/organizations/{org}/usage{tail}"


async def test_the_usage_report_has_the_dashboards_shape(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    org_id = uuid.UUID(owner.org_id)
    await UsageService.record(db_session, org_id, "api_call", 600)
    await UsageService.record(db_session, org_id, "llm_tokens_input", 120_000)
    r = await api.get(usage_url(owner.org_id), headers=owner.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    now = datetime.now(timezone.utc)
    assert body["plan"] == "free" and body["period"] == f"{now.year}-{now.month:02d}"
    assert body["usage"]["api_call"] == {"used": 600, "limit": 1000, "pct": 60.0}
    assert body["usage"]["llm_tokens_input"] == {"used": 120_000, "limit": 500_000, "pct": 24.0}
    assert body["usage"]["whatsapp_message"] == {"used": 0, "limit": 100, "pct": 0.0}
    assert set(body["usage"]) == {"llm_tokens_input", "llm_tokens_output", "api_call", "whatsapp_message", "workflow_execution"}
    assert set(body["resources"]) == {"agents", "knowledge_bases", "team_members"} and body["resources"]["team_members"]["used"] == 1


async def test_the_usage_report_can_ask_for_another_month(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    db_session.add(UsageSummary(organization_id=uuid.UUID(owner.org_id), period_year=2026, period_month=3, event_type="api_call", total_quantity=250))
    await db_session.flush()
    body = (await api.get(usage_url(owner.org_id) + "?year=2026&month=3", headers=owner.headers)).json()
    assert body["period"] == "2026-03" and body["usage"]["api_call"]["used"] == 250 and body["usage"]["api_call"]["pct"] == 25.0
    assert (await api.get(usage_url(owner.org_id) + "?year=2019&month=3", headers=owner.headers)).json()["usage"]["api_call"]["used"] == 0


@pytest.mark.parametrize("query", ["?month=13", "?month=0", "?year=1999&month=1", "?year=abc"])
async def test_a_bad_period_is_refused(api: httpx.AsyncClient, query: str) -> None:
    owner = await register(api)
    assert (await api.get(usage_url(owner.org_id) + query, headers=owner.headers)).status_code == 422


@pytest.mark.parametrize("role", ["operator", "admin"])
async def test_an_operator_or_above_reads_the_report(api: httpx.AsyncClient, db_session: AsyncSession, role: str) -> None:
    owner = await register(api)
    member = await add_member(db_session, api, owner, role)
    assert (await api.get(usage_url(owner.org_id), headers=member.headers)).status_code == 200


async def test_a_viewer_cannot_read_the_report(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer = await add_member(db_session, api, owner, "viewer")
    assert (await api.get(usage_url(owner.org_id), headers=viewer.headers)).status_code == 403


async def test_the_report_needs_a_login_and_membership(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    assert (await api.get(usage_url(a.org_id))).status_code == 401
    assert (await api.get(usage_url(a.org_id), headers=b.headers)).status_code == 403


async def test_the_report_shows_the_organizations_own_plan(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    await db_session.execute(text("UPDATE organizations SET plan = 'pro' WHERE id = :id"), {"id": owner.org_id})
    body = (await api.get(usage_url(owner.org_id), headers=owner.headers)).json()
    assert body["plan"] == "pro" and body["usage"]["api_call"]["limit"] == 100_000 and body["resources"]["agents"]["limit"] == -1


async def test_the_event_log_is_for_admins_only(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    admin = await add_member(db_session, api, owner, "admin")
    assert (await api.get(usage_url(owner.org_id, "/events"), headers=operator.headers)).status_code == 403
    assert (await api.get(usage_url(owner.org_id, "/events"), headers=admin.headers)).status_code == 200
    assert (await api.get(usage_url(owner.org_id, "/events"), headers=owner.headers)).status_code == 200
    assert (await api.get(usage_url(owner.org_id, "/events"))).status_code == 401


async def test_the_event_log_lists_newest_first_and_filters_and_pages(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    org_id = uuid.UUID(owner.org_id)
    for quantity in (1, 2, 3):
        await UsageService.record(db_session, org_id, "api_call", quantity, metadata={"n": quantity})
    await UsageService.record(db_session, org_id, "whatsapp_message")
    page = (await api.get(usage_url(owner.org_id, "/events"), headers=owner.headers)).json()
    assert page["total"] == 4 and page["limit"] == 100 and page["offset"] == 0
    assert [e["event_type"] for e in page["items"]] == ["whatsapp_message", "api_call", "api_call", "api_call"]
    assert [e["quantity"] for e in page["items"] if e["event_type"] == "api_call"] == [3, 2, 1]
    assert page["items"][1]["metadata"] == {"n": 3} and set(page["items"][0]) == {"id", "event_type", "quantity", "model", "conversation_id", "agent_version_id", "metadata", "recorded_at"}
    only = (await api.get(usage_url(owner.org_id, "/events") + "?event_type=api_call&limit=2&offset=1", headers=owner.headers)).json()
    assert only["total"] == 3 and [e["quantity"] for e in only["items"]] == [2, 1]
    assert (await api.get(usage_url(owner.org_id, "/events") + "?limit=501", headers=owner.headers)).status_code == 422


async def test_the_event_log_shows_only_the_organizations_own_events(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    await UsageService.record(db_session, uuid.UUID(a.org_id), "api_call", 7)
    await UsageService.record(db_session, uuid.UUID(b.org_id), "api_call", 9)
    items = (await api.get(usage_url(a.org_id, "/events"), headers=a.headers)).json()["items"]
    assert [e["quantity"] for e in items] == [7]
    assert (await api.get(usage_url(a.org_id, "/events"), headers=b.headers)).status_code == 403


# ================================================================== plans and limits
def test_the_free_plan_allows_a_thousand_api_calls() -> None:
    assert BillingService.get_plan_limits("free")["api_call"] == 1000


def test_the_pro_plan_has_unlimited_agents_and_a_hundred_thousand_calls() -> None:
    assert BillingService.get_plan_limits("pro")["api_call"] == 100_000
    assert [BillingService.get_plan_limits("pro")[k] for k in ("agents", "knowledge_bases", "team_members")] == [-1, -1, -1]


def test_the_plans_are_the_ones_of_the_brief() -> None:
    assert set(PLAN_LIMITS) == {"free", "starter", "pro"}
    assert PLAN_LIMITS["free"] == {
        "llm_tokens_input": 500_000, "llm_tokens_output": 100_000, "api_call": 1_000, "whatsapp_message": 100, "workflow_execution": 50,
        "agents": 1, "knowledge_bases": 1, "team_members": 3,
    }
    assert PLAN_LIMITS["starter"]["whatsapp_message"] == 1_000 and PLAN_LIMITS["starter"]["team_members"] == 10 and PLAN_LIMITS["pro"]["workflow_execution"] == 5_000


def test_every_plan_has_every_limit_and_each_is_above_the_one_before() -> None:
    keys = set(PLAN_LIMITS["free"])
    assert all(set(limits) == keys for limits in PLAN_LIMITS.values())
    for key in keys:
        free, starter, pro = (PLAN_LIMITS[p][key] for p in ("free", "starter", "pro"))
        assert 0 < free < starter and (pro == -1 or starter < pro), key


@pytest.mark.parametrize("plan", ["enterprise", "growth", "", None, "PRO"])
def test_an_unknown_plan_gets_the_free_limits_never_more(plan: str | None) -> None:
    assert BillingService.get_plan_limits(plan) is PLAN_LIMITS["free"]


async def test_under_the_limit_is_allowed(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "api_call", 10)
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "api_call") == (True, None)


async def test_exactly_the_limit_is_allowed_and_one_more_is_not(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 99)
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "whatsapp_message", 1) == (True, None)  # the 100th
    allowed, reason = await BillingService.check_limit(shop.db, shop.org_id, "free", "whatsapp_message", 2)
    assert allowed is False and reason == "limit exceeded for whatsapp_message"


async def test_over_the_limit_is_refused_with_a_reason(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "api_call", 1_000)
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "api_call") == (False, "limit exceeded for api_call")
    assert await BillingService.check_limit(shop.db, shop.org_id, "starter", "api_call") == (True, None)  # a bigger plan, the same usage


async def test_an_unlimited_limit_is_always_allowed(shop: Shop) -> None:
    shop.db.add(UsageSummary(organization_id=shop.org_id, period_year=datetime.now(timezone.utc).year, period_month=datetime.now(timezone.utc).month, event_type="api_call", total_quantity=10**9))
    await shop.db.flush()
    assert await BillingService.check_limit(shop.db, shop.org_id, "pro", "api_call", 10**9) == (False, "limit exceeded for api_call")  # pro has a limit on calls...
    assert await BillingService.check_limit(shop.db, shop.org_id, "pro", "agents", 10**6) == (True, None)  # ...and none on agents
    assert await BillingService.check_limit(shop.db, shop.org_id, "pro", "team_members", 10**6) == (True, None)


async def test_a_kind_the_plan_has_no_limit_for_is_allowed(shop: Shop) -> None:
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "carrier_pigeons", 10**9) == (True, None)


async def test_last_months_usage_does_not_count_against_this_month(shop: Shop) -> None:
    shop.db.add(UsageSummary(organization_id=shop.org_id, period_year=2020, period_month=1, event_type="api_call", total_quantity=10**6))
    await shop.db.flush()
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "api_call") == (True, None)


async def test_the_resource_limits_count_what_exists(shop: Shop) -> None:
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "agents") == (True, None)
    shop.db.add(Agent(organization_id=shop.org_id, name="Rihla", status="active"))
    shop.db.add(Agent(organization_id=shop.org_id, name="Brouillon", status="draft"))  # a draft is not a published agent
    await shop.db.flush()
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "agents") == (False, "limit exceeded for agents")
    assert await BillingService.check_limit(shop.db, shop.org_id, "starter", "agents") == (True, None)
    for _ in range(3):
        await new_user(shop.db, shop.org_id)
    assert await BillingService.check_limit(shop.db, shop.org_id, "free", "team_members") == (False, "limit exceeded for team_members")  # 3 allowed, 3 there, one more asked


async def test_the_usage_report_has_used_limit_and_pct(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "api_call", 6_000)
    await UsageService.record(shop.db, shop.org_id, "llm_tokens_input", 120_000)
    report = await BillingService.get_usage_report(shop.db, shop.org_id, "starter")
    now = datetime.now(timezone.utc)
    assert report["plan"] == "starter" and report["period"] == f"{now.year}-{now.month:02d}"
    assert report["usage"]["api_call"] == {"used": 6_000, "limit": 10_000, "pct": 60.0}
    assert report["usage"]["llm_tokens_input"] == {"used": 120_000, "limit": 5_000_000, "pct": 2.4}
    assert report["usage"]["workflow_execution"] == {"used": 0, "limit": 500, "pct": 0.0}


async def test_the_report_marks_unlimited_resources_with_minus_one(shop: Shop) -> None:
    report = await BillingService.get_usage_report(shop.db, shop.org_id, "pro")
    assert report["resources"]["agents"] == {"used": 0, "limit": -1, "pct": 0.0}


async def test_an_unknown_plan_is_reported_as_free(shop: Shop) -> None:
    assert (await BillingService.get_usage_report(shop.db, shop.org_id, "platinum"))["plan"] == "free"


async def test_usage_over_the_limit_reports_more_than_a_hundred_percent(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 150)
    assert (await BillingService.get_usage_report(shop.db, shop.org_id, "free"))["usage"]["whatsapp_message"]["pct"] == 150.0


async def test_the_soft_check_warns_and_never_refuses(shop: Shop, caplog: pytest.LogCaptureFixture) -> None:
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 100)
    with caplog.at_level(logging.WARNING):
        assert await BillingService.warn_if_over_limit(shop.db, shop.org_id, "whatsapp_message", 1) is True
    assert "limit exceeded for whatsapp_message" in caplog.text and "plan free" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert await BillingService.warn_if_over_limit(shop.db, shop.org_id, "api_call", 1) is True
    assert caplog.text == ""


async def test_the_soft_check_never_raises() -> None:
    class Broken:
        async def execute(self, *_: Any, **__: Any) -> Any:
            raise RuntimeError("down")

    assert await BillingService.warn_if_over_limit(Broken(), uuid.uuid4(), "api_call") is True  # type: ignore[arg-type]


def test_the_module_says_limits_are_enforced_since_phase_7() -> None:
    assert "*enforced*" in (billing_service.__doc__ or "") and "UsageLimitExceeded" in (billing_service.__doc__ or "")


async def test_a_new_organization_starts_on_the_free_plan(shop: Shop) -> None:
    assert (await shop.db.get(Organization, shop.org_id)).plan == "free"


async def test_the_database_default_is_free_too(shop: Shop) -> None:
    await shop.db.execute(text("INSERT INTO organizations (id, name, slug) VALUES (:id, 'Raw', :slug)"), {"id": str(uuid.uuid4()), "slug": f"raw-{uuid.uuid4().hex[:8]}"})
    plans = (await shop.db.execute(text("SELECT plan FROM organizations WHERE name = 'Raw'"))).scalars().all()
    assert plans == ["free"]


async def test_registering_gives_the_new_organization_the_free_plan(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    assert (await api.get(usage_url(owner.org_id), headers=owner.headers)).json()["plan"] == "free"


# ================================================================== SLA
def test_the_sla_hours_follow_the_priority() -> None:
    assert SLA_HOURS["high"] == 2 and SLA_HOURS["low"] == 24 and SLA_HOURS["normal"] == SLA_HOURS["medium"] == 8 and SLA_HOURS["urgent"] == 1
    assert {p.value for p in ConversationPriorityEnum} <= set(SLA_HOURS)  # every priority the inbox has, has a deadline


@pytest.mark.parametrize(("priority", "hours"), [("urgent", 1), ("high", 2), ("normal", 8), ("low", 24)])
async def test_set_sla_gives_the_deadline_of_the_priority(shop: Shop, priority: str, hours: int) -> None:
    conversation = await shop.conversation()
    conversation.priority = ConversationPriorityEnum(priority)
    await SLAService.set_sla(shop.db, conversation)
    assert abs((conversation.sla_due_at - (utcnow() + timedelta(hours=hours))).total_seconds()) < 60


async def test_set_sla_on_high_priority_is_two_hours_from_now(shop: Shop) -> None:
    conversation = await shop.conversation()
    conversation.priority = ConversationPriorityEnum.HIGH
    before = utcnow()
    await SLAService.set_sla(shop.db, conversation)
    assert before + timedelta(hours=2) <= conversation.sla_due_at <= utcnow() + timedelta(hours=2)


async def test_set_sla_on_low_priority_is_a_day_from_now(shop: Shop) -> None:
    conversation = await shop.conversation()
    conversation.priority = ConversationPriorityEnum.LOW
    await SLAService.set_sla(shop.db, conversation)
    assert abs((conversation.sla_due_at - utcnow()).total_seconds() - 24 * 3600) < 60


async def test_a_new_conversation_gets_its_deadline(shop: Shop) -> None:
    conversation = await shop.conversation()
    assert conversation.priority == ConversationPriorityEnum.NORMAL
    assert abs((conversation.sla_due_at - utcnow()).total_seconds() - 8 * 3600) < 60


async def test_changing_the_priority_starts_the_clock_again(shop: Shop) -> None:
    conversation = await shop.conversation()
    conversation.sla_due_at = utcnow() - timedelta(hours=5)  # overdue
    await svc.set_priority(shop.db, shop.org_id, conversation.id, "high")
    assert abs((conversation.sla_due_at - utcnow()).total_seconds() - 2 * 3600) < 60
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0


async def test_the_priority_route_updates_the_deadline(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = Shop(db_session, uuid.UUID(owner.org_id))
    conversation = await shop.conversation()
    r = await api.patch(f"/api/v1/organizations/{owner.org_id}/conversations/{conversation.id}/priority", headers=owner.headers, json={"priority": "urgent"})
    assert r.status_code == 200, r.text
    due = datetime.fromisoformat(r.json()["sla_due_at"].replace("Z", "+00:00"))
    assert r.json()["priority"] == "urgent" and abs((due - utcnow()).total_seconds() - 3600) < 60


async def overdue(shop: Shop, hours_ago: float = 1, **inquiry: Any) -> Any:
    conversation = await shop.conversation(**inquiry)
    conversation.sla_due_at = utcnow() - timedelta(hours=hours_ago)
    await shop.db.flush()
    return conversation


async def test_no_conversations_means_none_overdue(shop: Shop) -> None:
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0 and await SLAService.get_overdue_conversations(shop.db, shop.org_id) == []


async def test_a_conversation_past_its_deadline_is_overdue(shop: Shop) -> None:
    conversation = await overdue(shop)
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 1
    assert [c.id for c in await SLAService.get_overdue_conversations(shop.db, shop.org_id)] == [conversation.id]


async def test_a_conversation_within_its_deadline_is_not_overdue(shop: Shop) -> None:
    await shop.conversation()
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0


async def test_a_conversation_without_a_deadline_is_never_overdue(shop: Shop) -> None:
    conversation = await shop.conversation()
    conversation.sla_due_at = None  # one that predates the alerting
    await shop.db.flush()
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0


@pytest.mark.parametrize("status", [ConversationStatusEnum.RESOLVED, ConversationStatusEnum.CLOSED])
async def test_resolved_and_closed_conversations_are_not_overdue(shop: Shop, status: ConversationStatusEnum) -> None:
    conversation = await overdue(shop)
    conversation.status = status
    await shop.db.flush()
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0 and await SLAService.get_overdue_conversations(shop.db, shop.org_id) == []


@pytest.mark.parametrize("status", [ConversationStatusEnum.OPEN, ConversationStatusEnum.ASSIGNED, ConversationStatusEnum.PENDING])
async def test_open_assigned_and_pending_conversations_can_be_overdue(shop: Shop, status: ConversationStatusEnum) -> None:
    conversation = await overdue(shop)
    conversation.status = status
    await shop.db.flush()
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 1


async def test_resolving_an_overdue_conversation_clears_the_alert(shop: Shop) -> None:
    conversation = await overdue(shop)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0


async def test_the_most_overdue_comes_first_and_the_list_is_cut_at_the_limit(shop: Shop) -> None:
    newest = await overdue(shop, 1)
    oldest = await overdue(shop, 30)
    middle = await overdue(shop, 5)
    assert [c.id for c in await SLAService.get_overdue_conversations(shop.db, shop.org_id)] == [oldest.id, middle.id, newest.id]
    assert [c.id for c in await SLAService.get_overdue_conversations(shop.db, shop.org_id, limit=2)] == [oldest.id, middle.id]
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 3  # the count is not cut


async def test_overdue_is_per_organization(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    await overdue(other)
    assert await SLAService.get_overdue_count(shop.db, shop.org_id) == 0 and await SLAService.get_overdue_count(shop.db, other.org_id) == 1


async def test_the_overdue_route_returns_the_count_and_the_conversations(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = Shop(db_session, uuid.UUID(owner.org_id))
    late = await overdue(shop, 3)
    await shop.conversation()  # on time
    r = await api.get(f"/api/v1/organizations/{owner.org_id}/sla/overdue", headers=owner.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["count"] == 1 and [c["id"] for c in body["conversations"]] == [str(late.id)]
    assert body["conversations"][0]["sla_due_at"] and body["conversations"][0]["priority"] == "normal" and "customer_name" in body["conversations"][0]


async def test_the_overdue_route_with_nothing_late(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    assert (await api.get(f"/api/v1/organizations/{owner.org_id}/sla/overdue", headers=owner.headers)).json() == {"count": 0, "conversations": []}


async def test_the_overdue_route_limits_the_list_not_the_count(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = Shop(db_session, uuid.UUID(owner.org_id))
    for hours in (1, 2, 3):
        await overdue(shop, hours)
    body = (await api.get(f"/api/v1/organizations/{owner.org_id}/sla/overdue?limit=2", headers=owner.headers)).json()
    assert body["count"] == 3 and len(body["conversations"]) == 2
    assert (await api.get(f"/api/v1/organizations/{owner.org_id}/sla/overdue?limit=0", headers=owner.headers)).status_code == 422


async def test_an_operator_reads_the_overdue_list_and_a_viewer_does_not(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    viewer = await add_member(db_session, api, owner, "viewer")
    url = f"/api/v1/organizations/{owner.org_id}/sla/overdue"
    assert (await api.get(url, headers=operator.headers)).status_code == 200
    assert (await api.get(url, headers=viewer.headers)).status_code == 403
    assert (await api.get(url)).status_code == 401


async def test_the_overdue_route_shows_only_the_callers_organization(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    await overdue(Shop(db_session, uuid.UUID(a.org_id)))
    assert (await api.get(f"/api/v1/organizations/{b.org_id}/sla/overdue", headers=b.headers)).json()["count"] == 0
    assert (await api.get(f"/api/v1/organizations/{a.org_id}/sla/overdue", headers=b.headers)).status_code == 403


def test_the_sla_module_is_the_one_the_conversation_service_uses() -> None:
    assert svc.SLAService is sla_service.SLAService


# ================================================================== the migration
def test_the_migration_adds_the_tables_and_makes_free_the_default() -> None:
    from pathlib import Path

    text_ = (Path(__file__).resolve().parents[1] / "alembic" / "versions" / "a9f1c3e5b7d2_usage_metering_and_free_plan.py").read_text(encoding="utf-8")
    assert "usage_events" in text_ and "usage_summaries" in text_ and "'free'" in text_ and "uq_usage_summaries_period_event" in text_
    assert "ix_usage_events_organization_id_recorded_at" in text_ and "ix_usage_events_organization_id_event_type_recorded_at" in text_
