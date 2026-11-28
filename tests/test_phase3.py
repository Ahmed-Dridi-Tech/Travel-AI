"""Phase 3: the workflow engine, its actions, the outbox processor, the approval routes and the inquiry integration.

The engine and processor tests run on the real test database (rolled-back transactions, like the rest of the suite); nothing is sent to
anyone and no URL is called. Time is a fake clock wherever a delay, a back-off or a timeout matters."""

import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import ToolRegistry, _start_workflow
from app.core.config import get_settings
from app.database.models import (
    AuditLog,
    Conversation,
    Inquiry,
    InquiryStatusEnum,
    InquiryTypeEnum,
    Membership,
    OutboxEvent,
    WorkflowApproval,
    WorkflowDefinition,
    WorkflowExecution,
    WorkflowStep,
)
from app.database.models.base import utcnow
from app.database.repositories import inquiry_repo
from app.nlp.entity_extractor import EntityResult
from app.services import inquiry_rules, workflow_actions
from app.services import workflow_engine as engine
from app.services.errors import ConflictError, NotFoundError
from app.services.workflow_actions import PermanentError
from app.services.workflow_graph import INQUIRY_APPROVAL_GRAPH, InvalidGraph, first_node_id, normalize_definition, validate_graph
from app.workers.outbox_processor import MAX_ATTEMPTS, OutboxProcessor, backoff_seconds
from tests.auth_helpers import Account, api, register  # noqa: F401  (fixture)
from tests.knowledge_helpers import new_org

workflow_engine = engine.workflow_engine

# ------------------------------------------------------------------ the graphs (the shape of the brief: keyed by node id)
GRAPH_VIP: dict[str, Any] = {
    "start_node": "start",
    "nodes": {
        "start": {"type": "trigger", "next_node": "check_vip"},
        "check_vip": {"type": "condition", "condition_expr": "context.customer_tier == 'vip'", "true_node": "approve_auto", "false_node": "human_review"},
        "human_review": {"type": "human_approval", "timeout_seconds": 86400, "next_node": "send_confirm", "reject_node": "send_reject"},
        "approve_auto": {"type": "action", "action_type": "update_inquiry_status", "params": {"status": "approved"}, "next_node": "send_confirm"},
        "send_confirm": {"type": "action", "action_type": "send_whatsapp", "params": {"template": "booking_confirmed"}, "next_node": "end"},
        "send_reject": {"type": "action", "action_type": "send_whatsapp", "params": {"template": "booking_rejected"}, "next_node": "end"},
        "end": {"type": "end"},
    },
}
GRAPH_END: dict[str, Any] = {"start_node": "start", "nodes": {"start": {"type": "trigger", "next_node": "end"}, "end": {"type": "end"}}}
GRAPH_DELAY: dict[str, Any] = {
    "start_node": "start",
    "nodes": {
        "start": {"type": "trigger", "next_node": "wait"},
        "wait": {"type": "delay", "delay_seconds": 3600, "next_node": "notify"},
        "notify": {"type": "action", "action_type": "send_whatsapp", "params": {"template": "reminder"}, "next_node": "end"},
        "end": {"type": "end"},
    },
}
GRAPH_STUBS: dict[str, Any] = {
    "start_node": "start",
    "nodes": {
        "start": {"type": "trigger", "next_node": "task"},
        "task": {"type": "action", "action_type": "create_task", "params": {"title": "Call the customer"}, "next_node": "hook"},
        "hook": {"type": "action", "action_type": "http_webhook", "params": {"url": "https://example.test/hook"}, "next_node": "end"},
        "end": {"type": "end"},
    },
}
GRAPH_UNKNOWN_ACTION: dict[str, Any] = {
    "start_node": "start",
    "nodes": {"start": {"type": "trigger", "next_node": "boom"}, "boom": {"type": "action", "action_type": "format_disk", "next_node": "end"}, "end": {"type": "end"}},
}
GRAPH_SEND_ONLY: dict[str, Any] = {
    "start_node": "start",
    "nodes": {"start": {"type": "trigger", "next_node": "send"}, "send": {"type": "action", "action_type": "send_whatsapp", "next_node": "end"}, "end": {"type": "end"}},
}
GRAPH_LOOP: dict[str, Any] = {
    "start_node": "start",
    "nodes": {
        "start": {"type": "trigger", "next_node": "again"},
        "again": {"type": "condition", "condition_expr": "context.go == true", "true_node": "again", "false_node": "end"},
        "end": {"type": "end"},
    },
}


# ------------------------------------------------------------------ helpers
class Clock:
    """A clock the tests move."""

    def __init__(self) -> None:
        self.now = utcnow()

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(engine, "_now", fake)
    return fake


def factory_for(db: AsyncSession) -> Callable[[], Any]:
    """A session factory handing out the test's own session (so the engine and the processor see the test's rows)."""

    @asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        yield db

    return factory


@dataclass
class World:
    db: AsyncSession
    org_id: uuid.UUID
    conversation_id: uuid.UUID

    async def inquiry(self, **values: Any) -> Inquiry:
        defaults: dict[str, Any] = dict(
            org_id=self.org_id, conversation_id=self.conversation_id, inquiry_type=InquiryTypeEnum.HOTEL, destination="Sousse", language="fr",
            raw_message="un hôtel à Sousse", status=InquiryStatusEnum.PENDING_APPROVAL, customer_phone="+21655123456", customer_name="Ahmed Dridi",
            callback_time="demain matin", travelers=2,
        )
        inquiry = await inquiry_repo.create(self.db, **{**defaults, **values})
        await self.db.commit()
        return inquiry

    async def definition(self, graph: dict[str, Any], *, trigger: str = "inquiry_created", status: str = "active", name: str = "Test flow") -> WorkflowDefinition:
        definition = WorkflowDefinition(organization_id=self.org_id, name=name, trigger_type=trigger, version=1, definition=graph, status=status)
        self.db.add(definition)
        await self.db.commit()
        return definition

    async def start(
        self, graph: dict[str, Any], *, payload: dict[str, Any] | None = None, key: str | None = None, inquiry: Inquiry | None = None, run: bool = True,
    ) -> tuple[WorkflowExecution, Inquiry]:
        """A definition, an inquiry and a triggered execution; walked from its first node when `run`."""
        await self.definition(graph)
        inquiry = inquiry or await self.inquiry()
        data = {"inquiry_id": str(inquiry.id), "customer_phone": inquiry.customer_phone, "intent": "hotel_inquiry", **(payload or {})}
        execution = await workflow_engine.trigger_workflow(self.db, self.org_id, "inquiry_created", data, key or f"inquiry_created:{inquiry.id}", inquiry.id)
        assert execution is not None
        await self.db.commit()
        if run:
            await workflow_engine._execute_from_node(self.db, execution, first_node_id(graph))
            await self.db.refresh(execution)
        return execution, inquiry

    async def steps(self, execution: WorkflowExecution) -> list[WorkflowStep]:
        rows = await self.db.execute(select(WorkflowStep).where(WorkflowStep.execution_id == execution.id).order_by(WorkflowStep.created_at))
        return list(rows.scalars().all())

    async def outbox(self, event_type: str | None = None) -> list[OutboxEvent]:
        stmt = select(OutboxEvent).where(OutboxEvent.organization_id == self.org_id).order_by(OutboxEvent.created_at)
        if event_type:
            stmt = stmt.where(OutboxEvent.event_type == event_type)
        return list((await self.db.execute(stmt)).scalars().all())


async def build_world(db: AsyncSession, org_id: uuid.UUID | None = None) -> World:
    """An organization (or the given one) with a conversation; everything that other tests may have left pending in the shared development
    database is set aside inside this test's transaction (rolled back at the end), so only this test's rows are processed."""
    await db.execute(text("UPDATE outbox_events SET status = 'delivered' WHERE status = 'pending'"))
    await db.execute(text("UPDATE workflow_executions SET next_retry_at = NULL WHERE next_retry_at IS NOT NULL"))
    await db.execute(text("UPDATE workflow_approvals SET timeout_at = NULL WHERE decided_at IS NULL AND timeout_at IS NOT NULL"))
    org_id = org_id or await new_org(db)
    conversation = Conversation(session_id=f"phase3-{uuid.uuid4()}", language="fr", org_id=org_id)
    db.add(conversation)
    await db.commit()
    return World(db, org_id, conversation.id)


@pytest_asyncio.fixture
async def world(db_session: AsyncSession) -> World:
    return await build_world(db_session)


# ================================================================== the condition evaluator (no database)
@pytest.mark.parametrize(
    ("expression", "context", "expected"),
    [
        ("context.tier == 'vip'", {"context": {"tier": "vip"}}, True),
        ("context.tier == 'vip'", {"context": {"tier": "regular"}}, False),
        ("context.tier != 'vip'", {"context": {"tier": "regular"}}, True),
        ("context.tier in ['vip', 'gold']", {"context": {"tier": "gold"}}, True),
        ("context.tier in ['vip', 'gold']", {"context": {"tier": "silver"}}, False),
        ("context.tier not in ['vip', 'gold']", {"context": {"tier": "silver"}}, True),
        ("context.travelers > 2", {"context": {"travelers": 4}}, True),
        ("context.travelers >= 5", {"context": {"travelers": 4}}, False),
        ("context.travelers > 2", {"context": {"travelers": "four"}}, False),  # a string is not a number: false, not a crash
        ("trigger.intent == 'hotel_inquiry'", {"trigger": {"intent": "hotel_inquiry"}}, True),
        ("$.trigger.intent == 'hotel_inquiry'", {"trigger": {"intent": "hotel_inquiry"}}, True),
        ("context.list[1] == 'b'", {"context": {"list": ["a", "b"]}}, True),
    ],
)
def test_condition_expressions_compare_context_values(expression: str, context: dict[str, Any], expected: bool) -> None:
    assert engine.evaluate_condition({"id": "c", "expression": expression}, context) is expected


def test_a_condition_on_an_unknown_key_is_false_and_never_raises() -> None:
    assert engine.evaluate_condition({"id": "c", "expression": "context.nothing_here == 'vip'"}, {"context": {"tier": "vip"}}) is False
    assert engine.evaluate_condition({"id": "c", "expression": "context.a.b.c == 1"}, {"context": {}}) is False


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os')",
        "__import__('os').system('echo pwned')",
        "__import__('os').system('echo pwned') == 0",
        "open('/etc/passwd').read()",
        "().__class__.__bases__[0].__subclasses__()",
        "exec('x = 1')",
        "context.tier == __import__('os').getcwd()",
        "lambda: 1",
        "1; import os",
    ],
)
def test_an_injection_attempt_is_just_a_false_condition(expression: str) -> None:
    """Conditions are parsed (a path, an operator, a literal), never evaluated as Python."""
    assert engine.evaluate_condition({"id": "c", "expression": expression}, {"context": {"tier": "vip"}}) is False


def test_the_evaluator_never_runs_python(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    def forbidden(*_: Any, **__: Any) -> None:
        raise AssertionError("eval/exec must never be called")

    monkeypatch.setattr(builtins, "eval", forbidden)
    monkeypatch.setattr(builtins, "exec", forbidden)
    assert engine.evaluate_condition({"id": "c", "expression": "context.tier == 'vip'"}, {"context": {"tier": "vip"}}) is True
    assert engine.evaluate_condition({"id": "c", "expression": "__import__('os')"}, {}) is False


def test_the_dict_form_of_a_condition_works_too() -> None:
    node = {"id": "c", "expression": {"path": "context.tier", "op": "in", "value": ["vip", "gold"]}}
    assert engine.evaluate_condition(node, {"context": {"tier": "vip"}}) is True
    assert engine.evaluate_condition({"id": "c", "expression": {"path": "context.tier", "op": "exists"}}, {"context": {}}) is False


def test_a_condition_with_no_expression_is_a_permanent_error() -> None:
    with pytest.raises(PermanentError):
        engine.evaluate_condition({"id": "c"}, {})


def test_the_condition_namespace_exposes_the_trigger_fields_as_context() -> None:
    execution = WorkflowExecution(trigger_payload={"customer_tier": "vip"}, context={"trigger": {"customer_tier": "vip"}, "step1": {"x": 1}})
    namespace = engine.condition_namespace(execution)
    assert namespace["context"]["customer_tier"] == "vip" and namespace["context"]["step1"] == {"x": 1} and namespace["trigger"]["customer_tier"] == "vip"


# ================================================================== the graph (no database)
def test_the_keyed_shape_of_the_brief_is_a_valid_graph() -> None:
    nodes = validate_graph(GRAPH_VIP)
    assert set(nodes) == {"start", "check_vip", "human_review", "approve_auto", "send_confirm", "send_reject", "end"}
    assert nodes["check_vip"]["on_true"] == "approve_auto" and nodes["check_vip"]["on_false"] == "human_review"
    assert nodes["check_vip"]["expression"] == "context.customer_tier == 'vip'"
    assert nodes["human_review"]["on_approved"] == "send_confirm" and nodes["human_review"]["on_rejected"] == "send_reject"
    assert nodes["approve_auto"]["action"] == "update_inquiry_status" and nodes["start"]["next"] == "check_vip"


def test_the_committed_list_shape_still_validates() -> None:
    assert len(validate_graph(INQUIRY_APPROVAL_GRAPH)) == 8
    assert first_node_id(INQUIRY_APPROVAL_GRAPH) == "trigger"


def test_seconds_become_hours_and_a_delay_keeps_its_seconds() -> None:
    nodes = validate_graph(GRAPH_VIP)
    assert nodes["human_review"]["timeout_hours"] == 24
    assert validate_graph(GRAPH_DELAY)["wait"]["params"] == {"seconds": 3600}


def test_normalizing_never_changes_the_definition_it_was_given() -> None:
    before = repr(GRAPH_VIP)
    normalize_definition(GRAPH_VIP)
    validate_graph(GRAPH_VIP)
    assert repr(GRAPH_VIP) == before


def test_the_start_node_names_where_a_run_begins() -> None:
    assert first_node_id(GRAPH_VIP) == "start"


@pytest.mark.parametrize(
    "broken",
    [
        {"nodes": {}},
        {"nodes": {"a": {"type": "trigger", "next_node": "ghost"}}},  # an edge to nowhere
        {"nodes": {"a": {"type": "end"}}},  # no trigger
        {"nodes": {"a": {"type": "trigger", "next_node": "b"}, "b": {"type": "trigger", "next_node": "a"}}},  # two triggers
        {"nodes": {"a": {"type": "teleport", "next_node": "a"}}},  # an unknown node type
        {"start_node": "ghost", "nodes": {"a": {"type": "trigger", "next_node": "b"}, "b": {"type": "end"}}},
        {"nodes": {"a": {"type": "trigger", "next_node": "b"}, "b": {"type": "action", "next_node": "c"}, "c": {"type": "end"}}},  # an action with no name
        {"nodes": {"a": {"type": "trigger", "next_node": "h"}, "h": {"type": "human_approval", "next_node": "e"}, "e": {"type": "end"}}},  # no reject branch
    ],
)
def test_a_broken_graph_is_refused(broken: dict[str, Any]) -> None:
    with pytest.raises(InvalidGraph):
        validate_graph(broken)


def test_what_is_not_a_graph_is_refused() -> None:
    for junk in (None, [], "nodes", {"nodes": "x"}, {"nodes": [1, 2]}):
        with pytest.raises(InvalidGraph):
            validate_graph(junk)  # type: ignore[arg-type]


# ================================================================== triggering
async def test_no_matching_definition_means_no_execution(world: World) -> None:
    assert await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-none") is None


async def test_only_an_active_definition_of_the_same_organization_and_trigger_runs(world: World) -> None:
    other_org = await new_org(world.db)
    await world.definition(GRAPH_END, status="draft")
    await world.definition(GRAPH_END, status="archived", name="old")
    await world.definition(GRAPH_END, trigger="manual", name="manual")
    foreign = WorkflowDefinition(organization_id=other_org, name="theirs", trigger_type="inquiry_created", version=1, definition=GRAPH_END, status="active")
    world.db.add(foreign)
    await world.db.commit()
    assert await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-wrong") is None


async def test_triggering_creates_a_running_execution_on_the_first_node(world: World) -> None:
    definition = await world.definition(GRAPH_VIP)
    execution = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {"customer_tier": "vip"}, "k-first")
    assert execution is not None
    assert (execution.status, execution.current_node_id, execution.workflow_definition_id) == ("running", "start", definition.id)
    assert execution.organization_id == world.org_id and execution.trigger_payload == {"customer_tier": "vip"} and execution.idempotency_key == "k-first"


async def test_the_newest_active_version_is_the_one_that_runs(world: World) -> None:
    await world.definition(GRAPH_END, name="v")
    newer = WorkflowDefinition(organization_id=world.org_id, name="v", trigger_type="inquiry_created", version=2, definition=GRAPH_VIP, status="active")
    world.db.add(newer)
    await world.db.commit()
    execution = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-ver")
    assert execution is not None and execution.workflow_definition_id == newer.id


async def test_the_same_idempotency_key_returns_the_same_execution(world: World) -> None:
    await world.definition(GRAPH_END)
    first = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {"a": 1}, "k-twice")
    await world.db.commit()
    second = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {"a": 2}, "k-twice")
    assert first is not None and second is not None and second.id == first.id
    count = (await world.db.execute(select(func.count()).select_from(WorkflowExecution).where(WorkflowExecution.idempotency_key == "k-twice"))).scalar_one()
    assert count == 1
    assert len(await world.outbox("workflow.start")) == 1  # and it was announced once


async def test_a_trigger_writes_a_start_event_in_the_same_transaction(world: World) -> None:
    await world.definition(GRAPH_END)
    execution = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-start")
    assert execution is not None
    (event,) = await world.outbox("workflow.start")
    assert event.payload == {"execution_id": str(execution.id)} and event.status == "pending"


async def test_the_inquiry_is_linked_to_its_first_execution_only(world: World) -> None:
    await world.definition(GRAPH_END)
    await world.definition(GRAPH_END, trigger="inquiry_approved", name="approved")
    inquiry = await world.inquiry()
    first = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-link-1", inquiry.id)
    await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_approved", {}, "k-link-2", inquiry.id)
    await world.db.refresh(inquiry)
    assert first is not None and inquiry.workflow_execution_id == first.id


async def test_an_inquiry_of_another_organization_is_never_linked(world: World) -> None:
    await world.definition(GRAPH_END)
    other = await build_world(world.db)
    foreign = await other.inquiry()
    execution = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-foreign", foreign.id)
    await world.db.refresh(foreign)
    assert execution is not None and foreign.workflow_execution_id is None


# ================================================================== walking the graph
async def test_a_trigger_node_is_passed_through_to_the_next(world: World) -> None:
    execution, _ = await world.start(GRAPH_END)
    steps = await world.steps(execution)
    assert [(s.node_id, s.node_type, s.status) for s in steps] == [("start", "trigger", "completed"), ("end", "end", "completed")]


async def test_an_end_node_completes_the_execution(world: World) -> None:
    execution, _ = await world.start(GRAPH_END)
    assert execution.status == "completed" and execution.completed_at is not None and execution.next_retry_at is None


async def test_a_condition_takes_the_true_branch(world: World) -> None:
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "vip"})
    assert [s.node_id for s in await world.steps(execution)] == ["start", "check_vip", "approve_auto", "send_confirm", "end"]
    assert execution.status == "completed"
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED  # the VIP was approved by the workflow, no human involved


async def test_a_condition_takes_the_false_branch(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    assert [s.node_id for s in await world.steps(execution)] == ["start", "check_vip", "human_review"]
    assert execution.status == "waiting_human"


async def test_a_condition_on_a_missing_key_takes_the_false_branch(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP)  # no customer_tier at all
    assert execution.status == "waiting_human"


async def test_a_condition_step_records_its_result(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "vip"})
    check = next(s for s in await world.steps(execution) if s.node_id == "check_vip")
    assert check.output_data == {"result": True}


async def test_an_action_runs_its_handler_and_stores_the_output(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "vip"})
    send = next(s for s in await world.steps(execution) if s.node_id == "send_confirm")
    assert send.status == "completed" and send.output_data["status"] == "queued"
    (event,) = await world.outbox("whatsapp_message")
    assert send.output_data["outbox_event_id"] == str(event.id)
    assert execution.context["send_confirm"] == send.output_data  # later nodes can read it


async def test_a_human_approval_node_stops_the_execution_and_asks(world: World) -> None:
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    assert execution.status == "waiting_human" and execution.current_node_id == "human_review" and execution.next_retry_at is None
    (approval,) = (await world.db.execute(select(WorkflowApproval).where(WorkflowApproval.execution_id == execution.id))).scalars().all()
    assert approval.decided_at is None and approval.decision is None and approval.inquiry_id == inquiry.id and approval.organization_id == world.org_id
    assert approval.timeout_at is not None and approval.timeout_at - approval.requested_at > timedelta(hours=23)  # 86400 s
    assert await world.outbox("whatsapp_message") == []  # nothing is sent while a person decides


async def test_reaching_the_approval_twice_asks_once(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    await workflow_engine._execute_from_node(world.db, execution, "human_review")
    count = (await world.db.execute(select(func.count()).select_from(WorkflowApproval).where(WorkflowApproval.execution_id == execution.id))).scalar_one()
    assert count == 1


async def test_a_delay_node_queues_its_wake_up_and_stops(world: World, clock: Clock) -> None:
    execution, _ = await world.start(GRAPH_DELAY)
    assert execution.status == "running" and execution.current_node_id == "wait"
    (event,) = await world.outbox("resume_workflow")
    assert event.payload == {"execution_id": str(execution.id), "node_id": "wait"} and event.status == "pending"
    assert event.process_after == execution.next_retry_at and event.process_after >= clock.now + timedelta(seconds=3599)
    assert [s.node_id for s in await world.steps(execution)] == ["start", "wait"]  # it did not go on to notify


async def test_after_the_delay_the_execution_continues(world: World, clock: Clock) -> None:
    execution, _ = await world.start(GRAPH_DELAY)
    clock.advance(3601)
    resumed = await workflow_engine.resume_after_delay(world.db, execution.id, "wait")
    assert resumed is not None
    await world.db.refresh(execution)
    assert execution.status == "completed" and [s.node_id for s in await world.steps(execution)] == ["start", "wait", "notify", "end"]
    assert len(await world.outbox("whatsapp_message")) == 1


async def test_before_the_delay_is_over_nothing_resumes(world: World, clock: Clock) -> None:
    execution, _ = await world.start(GRAPH_DELAY)
    clock.advance(600)
    assert await workflow_engine.resume_after_delay(world.db, execution.id, "wait") is None
    await world.db.refresh(execution)
    assert execution.status == "running" and execution.current_node_id == "wait"


async def test_a_stale_wake_up_for_another_node_is_ignored(world: World, clock: Clock) -> None:
    execution, _ = await world.start(GRAPH_DELAY)
    clock.advance(7200)
    assert await workflow_engine.resume_after_delay(world.db, execution.id, "some_other_node") is None
    await world.db.refresh(execution)
    assert execution.status == "running" and execution.current_node_id == "wait"


async def test_an_unknown_action_fails_the_execution_at_once(world: World) -> None:
    execution, _ = await world.start(GRAPH_UNKNOWN_ACTION)
    assert execution.status == "failed" and "unknown action" in (execution.error_message or "")
    boom = next(s for s in await world.steps(execution) if s.node_id == "boom")
    assert boom.status == "failed" and boom.error_message


async def test_a_failing_action_is_retried_with_a_backoff_then_the_execution_fails(
    world: World, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}

    async def flaky(ctx: Any, params: dict[str, Any]) -> dict[str, Any]:
        calls["n"] += 1
        raise RuntimeError("provider down")

    monkeypatch.setitem(workflow_actions.ACTION_HANDLERS, "send_whatsapp", flaky)
    execution, _ = await world.start(GRAPH_SEND_ONLY)
    assert execution.status == "running" and execution.attempt_count == 2 and execution.next_retry_at is not None  # waiting for its retry
    assert execution.next_retry_at > clock.now and "provider down" in (execution.error_message or "")
    clock.advance(3600)
    assert await engine.run_execution(execution.id, session_factory=factory_for(world.db)) == "running"
    clock.advance(3600)
    assert await engine.run_execution(execution.id, session_factory=factory_for(world.db)) == "failed"
    assert calls["n"] == 3  # three attempts, no more
    await world.db.refresh(execution)
    assert execution.status == "failed" and execution.completed_at is not None


async def test_a_graph_that_loops_forever_is_stopped(world: World) -> None:
    execution, _ = await world.start(GRAPH_LOOP, payload={"go": True})
    assert execution.status == "failed" and "node limit" in (execution.error_message or "")


async def test_an_execution_with_a_deleted_definition_fails_with_a_clear_message(world: World) -> None:
    execution, _ = await world.start(GRAPH_END, run=False)
    await world.db.execute(text("UPDATE workflow_definitions SET definition = '{\"nodes\": []}'::jsonb WHERE id = :id"), {"id": execution.workflow_definition_id})
    await world.db.commit()
    await workflow_engine._execute_from_node(world.db, execution, "start")
    await world.db.refresh(execution)
    assert execution.status == "failed" and "invalid" in (execution.error_message or "")


async def test_a_step_that_completed_is_never_run_again(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "vip"})
    before = len(await world.outbox("whatsapp_message"))
    await workflow_engine._execute_from_node(world.db, execution, "send_confirm")  # a restart at an already completed node
    await world.db.refresh(execution)
    assert len(await world.outbox("whatsapp_message")) == before and execution.status == "completed"


async def test_execute_action_dispatches_by_name_and_returns_the_output(world: World) -> None:
    execution, _ = await world.start(GRAPH_END, run=False)
    output = await workflow_engine._execute_action(world.db, execution, {"id": "x", "type": "action", "action_type": "create_task", "params": {"title": "t"}})
    assert output["status"] == "queued"
    with pytest.raises(PermanentError):
        await workflow_engine._execute_action(world.db, execution, {"id": "x", "type": "action", "action_type": "rm_rf"})


# ================================================================== the human decision
async def test_approving_continues_the_workflow_to_its_end(world: World) -> None:
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    resumed = await workflow_engine.resume_after_approval(world.db, execution.id, True, None, "ok", org_id=world.org_id, decided_by_name="Sarra")
    assert resumed.status == "completed"
    assert [s.node_id for s in await world.steps(execution)] == ["start", "check_vip", "human_review", "send_confirm", "end"]
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED and inquiry.approved_by == "Sarra" and inquiry.approval_notes == "ok"
    (event,) = await world.outbox("whatsapp_message")
    assert event.payload["template"] == "booking_confirmed" and event.payload["phone"] == "+21655123456"


async def test_rejecting_takes_the_reject_branch(world: World) -> None:
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    resumed = await workflow_engine.resume_after_approval(world.db, execution.id, False, None, "too late", org_id=world.org_id)
    assert resumed.status == "completed"
    assert [s.node_id for s in await world.steps(execution)][-2:] == ["send_reject", "end"]
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.REJECTED
    (event,) = await world.outbox("whatsapp_message")
    assert event.payload["template"] == "booking_rejected"


async def test_the_decision_is_stored_on_the_approval_and_the_step(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    await workflow_engine.resume_after_approval(world.db, execution.id, True, None, "fine", org_id=world.org_id)
    approval = (await world.db.execute(select(WorkflowApproval).where(WorkflowApproval.execution_id == execution.id))).scalar_one()
    assert approval.decision == "approved" and approval.decided_at is not None and approval.notes == "fine"
    step = next(s for s in await world.steps(execution) if s.node_id == "human_review")
    assert step.status == "completed" and step.output_data["decision"] == "approved" and step.output_data["path"] == "approved"


async def test_an_execution_that_is_not_waiting_cannot_be_decided(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "vip"})  # already completed
    with pytest.raises(ConflictError):
        await workflow_engine.resume_after_approval(world.db, execution.id, True, None, None, org_id=world.org_id)


async def test_a_second_decision_is_refused(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    await workflow_engine.resume_after_approval(world.db, execution.id, True, None, None, org_id=world.org_id)
    with pytest.raises(ConflictError):
        await workflow_engine.resume_after_approval(world.db, execution.id, False, None, None, org_id=world.org_id)


async def test_another_organizations_execution_is_not_found(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    stranger = await new_org(world.db)
    with pytest.raises(NotFoundError):
        await workflow_engine.resume_after_approval(world.db, execution.id, True, None, None, org_id=stranger)
    with pytest.raises(NotFoundError):
        await workflow_engine.resume_after_approval(world.db, uuid.uuid4(), True, None, None, org_id=world.org_id)


async def test_an_inquiry_decided_elsewhere_blocks_the_workflow_decision(world: World) -> None:
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    inquiry.status = InquiryStatusEnum.APPROVED
    await world.db.commit()
    with pytest.raises(ConflictError):
        await workflow_engine.resume_after_approval(world.db, execution.id, True, None, None, org_id=world.org_id)


async def test_the_engine_object_takes_a_bool_or_the_module_function_a_word(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    with pytest.raises(ValueError):
        await engine.resume_after_approval(world.db, execution.id, "maybe")


async def test_an_approval_that_ran_out_of_time_is_rejected_by_the_sweeper(world: World, clock: Clock) -> None:
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    clock.advance(86400 + 60)
    assert (await engine.sweep_workflows(factory_for(world.db)))["timed_out"] == 1
    await world.db.refresh(execution)
    await world.db.refresh(inquiry)
    assert execution.status == "completed" and inquiry.status == InquiryStatusEnum.REJECTED


async def test_an_approval_still_in_time_is_left_alone_by_the_sweeper(world: World, clock: Clock) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    clock.advance(3600)
    assert (await engine.sweep_workflows(factory_for(world.db)))["timed_out"] == 0
    await world.db.refresh(execution)
    assert execution.status == "waiting_human"


async def test_the_sweeper_restarts_an_execution_whose_worker_died(world: World, clock: Clock) -> None:
    execution, _ = await world.start(GRAPH_END, run=False)
    execution.next_retry_at = clock.now - timedelta(seconds=5)  # the lease of a worker that never came back
    await world.db.commit()
    assert (await engine.sweep_workflows(factory_for(world.db)))["resumed"] == 1
    await world.db.refresh(execution)
    assert execution.status == "completed"


async def test_advance_to_decision_runs_a_just_triggered_execution_up_to_its_approval(world: World) -> None:
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"}, run=False)
    reached = await engine.advance_to_decision(world.db, execution.id)
    assert reached.status == "waiting_human"


# ================================================================== the action handlers
async def test_send_whatsapp_queues_an_event_with_the_right_payload(world: World) -> None:
    execution, _ = await world.start(GRAPH_END, run=False)
    out = await workflow_actions.handle_send_whatsapp(world.db, execution, {"template": "booking_confirmed", "variables": {"ref": "AB12"}})
    (event,) = await world.outbox("whatsapp_message")
    assert out == {"outbox_event_id": str(event.id), "status": "queued"}
    assert event.organization_id == world.org_id and event.status == "pending"
    assert event.payload["phone"] == "+21655123456" and event.payload["template"] == "booking_confirmed" and event.payload["variables"] == {"ref": "AB12"}


async def test_send_whatsapp_prefers_the_phone_in_the_params(world: World) -> None:
    execution, _ = await world.start(GRAPH_END, run=False)
    await workflow_actions.handle_send_whatsapp(world.db, execution, {"phone": "+21699000111", "template": "t"})
    (event,) = await world.outbox("whatsapp_message")
    assert event.payload["phone"] == "+21699000111"


async def test_send_whatsapp_without_a_number_is_skipped_not_failed(world: World) -> None:
    inquiry = await world.inquiry(customer_phone=None)
    execution = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "k-nophone") if await world.definition(GRAPH_END) else None
    assert execution is not None and inquiry is not None
    assert await workflow_actions.handle_send_whatsapp(world.db, execution, {"template": "t"}) == {"status": "skipped", "reason": "no_phone"}
    assert await world.outbox("whatsapp_message") == []


async def test_update_inquiry_status_changes_it_through_the_guard(world: World) -> None:
    execution, inquiry = await world.start(GRAPH_END, run=False)
    out = await workflow_actions.handle_update_inquiry_status(world.db, execution, {"status": "approved"})
    assert out == {"inquiry_id": str(inquiry.id), "previous_status": "pending_approval", "new_status": "approved"}
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED and inquiry.approved_by == "workflow"


async def test_update_inquiry_status_cannot_reopen_a_finished_inquiry(world: World) -> None:
    inquiry = await world.inquiry(status=InquiryStatusEnum.APPROVED)
    execution, _ = await world.start(GRAPH_END, inquiry=inquiry, run=False)
    with pytest.raises(PermanentError):
        await workflow_actions.handle_update_inquiry_status(world.db, execution, {"status": "pending_approval"})
    with pytest.raises(PermanentError):  # nor flip a decision
        await workflow_actions.handle_update_inquiry_status(world.db, execution, {"status": "rejected"})


async def test_update_inquiry_status_with_the_same_status_changes_nothing(world: World) -> None:
    inquiry = await world.inquiry(status=InquiryStatusEnum.APPROVED)
    execution, _ = await world.start(GRAPH_END, inquiry=inquiry, run=False)
    out = await workflow_actions.handle_update_inquiry_status(world.db, execution, {"status": "approved"})
    assert out["previous_status"] == out["new_status"] == "approved"


async def test_update_inquiry_status_refuses_an_unknown_status_and_a_foreign_inquiry(world: World) -> None:
    execution, _ = await world.start(GRAPH_END, run=False)
    with pytest.raises(PermanentError):
        await workflow_actions.handle_update_inquiry_status(world.db, execution, {"status": "teleported"})
    other = await build_world(world.db)
    foreign = await other.inquiry()
    execution.trigger_payload = {"inquiry_id": str(foreign.id)}
    execution.inquiry_id = None
    with pytest.raises(PermanentError):
        await workflow_actions.handle_update_inquiry_status(world.db, execution, {"status": "approved"})


async def test_the_transition_guard_is_the_one_the_dashboard_uses() -> None:
    S = InquiryStatusEnum
    inquiry_rules.check_transition(S.PENDING_APPROVAL, S.APPROVED)
    inquiry_rules.check_transition(S.APPROVED, S.HANDLED)
    inquiry_rules.check_transition(S.APPROVED, S.APPROVED)
    for current, target in ((S.APPROVED, S.PENDING_APPROVAL), (S.REJECTED, S.PENDING), (S.APPROVED, S.REJECTED), (S.CLOSED, S.APPROVED)):
        with pytest.raises(ConflictError):
            inquiry_rules.check_transition(current, target)


async def test_create_task_and_http_webhook_only_write_outbox_events(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_network(*_: Any, **__: Any) -> None:
        raise AssertionError("the engine must never call a URL itself")

    monkeypatch.setattr(httpx.AsyncClient, "request", no_network)
    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)
    execution, _ = await world.start(GRAPH_STUBS)
    assert execution.status == "completed"
    assert len(await world.outbox("task_created")) == 1
    (hook,) = await world.outbox("http_webhook")
    assert hook.payload["params"]["url"] == "https://example.test/hook" and hook.status == "pending"  # queued, never called


async def test_the_builtin_inquiry_approval_workflow_still_runs(world: World) -> None:
    execution, inquiry = await world.start(INQUIRY_APPROVAL_GRAPH)
    assert execution.status == "waiting_human" and [s.node_id for s in await world.steps(execution)][:3] == ["trigger", "create_inquiry", "notify_internal"]
    assert len(await world.outbox("notification.internal")) == 1
    resumed = await workflow_engine.resume_after_approval(world.db, execution.id, True, None, None, org_id=world.org_id)
    assert resumed.status == "completed"
    notify = next(s for s in await world.steps(execution) if s.node_id == "notify_customer_approved")
    assert notify.output_data["whatsapp"] == "not_configured"  # Twilio is blanked in tests: nothing was sent
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED


async def test_the_builtin_workflow_queues_a_rejection_message(world: World) -> None:
    execution, _ = await world.start(INQUIRY_APPROVAL_GRAPH)
    await workflow_engine.resume_after_approval(world.db, execution.id, False, None, None, org_id=world.org_id)
    (event,) = await world.outbox("whatsapp_message")
    assert event.payload["template"] == "booking_rejected"


# ================================================================== the outbox processor
async def add_event(world: World, event_type: str = "whatsapp_message", *, after: timedelta = timedelta(seconds=-5), **payload: Any) -> OutboxEvent:
    event = OutboxEvent(
        organization_id=world.org_id, event_type=event_type, payload=payload or {"phone": "+21655123456", "template": "t"},
        process_after=utcnow() + after,
    )
    world.db.add(event)
    await world.db.commit()
    return event


def processor_for(world: World, clock: Clock | None = None, **kwargs: Any) -> OutboxProcessor:
    return OutboxProcessor(factory_for(world.db), poll_seconds=0.01, now=clock or utcnow, **kwargs)


async def test_a_pending_event_is_delivered_and_marked(world: World) -> None:
    event = await add_event(world)
    assert await processor_for(world).process_batch() == 1
    await world.db.refresh(event)
    assert event.status == "delivered" and event.delivered_at is not None and event.attempt_count == 0 and event.last_error is None


async def test_the_log_provider_logs_the_message_and_masks_the_number(world: World, caplog: pytest.LogCaptureFixture) -> None:
    await add_event(world, phone="+21655123456", template="booking_confirmed")
    with caplog.at_level(logging.INFO, logger="app.integrations.whatsapp_providers.log_provider"):
        await processor_for(world).process_batch()
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "booking_confirmed" in text and "***3456" in text and "+21655123456" not in text


async def test_a_failed_event_is_retried_later_with_a_longer_wait(world: World, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHATSAPP_PROVIDER", "buzzbip")  # with no API key every send is refused
    monkeypatch.setenv("BUZZBIP_API_KEY", "")
    get_settings.cache_clear()
    event = await add_event(world, after=timedelta(seconds=-5))
    event.process_after = clock.now - timedelta(seconds=5)
    await world.db.commit()
    processor = processor_for(world, clock)
    assert await processor.process_batch() == 1
    await world.db.refresh(event)
    assert (event.status, event.attempt_count) == ("pending", 1) and "WhatsAppProviderError" in (event.last_error or "") and "BUZZBIP_API_KEY" in (event.last_error or "")
    assert event.process_after == clock.now + timedelta(seconds=backoff_seconds(1))
    assert await processor.process_batch() == 0  # not due yet
    clock.advance(backoff_seconds(1) + 1)
    assert await processor.process_batch() == 1
    await world.db.refresh(event)
    assert (event.status, event.attempt_count) == ("pending", 2) and event.process_after == clock.now + timedelta(seconds=backoff_seconds(2))


async def test_after_three_failures_the_event_is_failed_for_good(world: World, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHATSAPP_PROVIDER", "buzzbip")
    get_settings.cache_clear()
    event = await add_event(world)
    event.process_after = clock.now - timedelta(seconds=1)
    await world.db.commit()
    processor = processor_for(world, clock)
    for _ in range(MAX_ATTEMPTS):
        assert await processor.process_batch() == 1
        clock.advance(3600)
        await world.db.refresh(event)
    assert event.status == "failed" and event.attempt_count == MAX_ATTEMPTS == 3 and event.delivered_at is None
    assert await processor.process_batch() == 0  # a failed event is never picked again
    await world.db.refresh(event)
    assert event.attempt_count == 3


async def test_an_unknown_provider_is_a_failure_too(world: World, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHATSAPP_PROVIDER", "carrier-pigeon")
    get_settings.cache_clear()
    event = await add_event(world)
    event.process_after = clock.now - timedelta(seconds=1)
    await world.db.commit()
    await processor_for(world, clock).process_batch()
    await world.db.refresh(event)
    assert event.status == "pending" and "carrier-pigeon" in (event.last_error or "")


async def test_an_event_nobody_handles_fails_at_once(world: World) -> None:
    event = await add_event(world, "telegram_message")
    await processor_for(world).process_batch()
    await world.db.refresh(event)
    assert event.status == "failed" and event.attempt_count == 1 and "no handler" in (event.last_error or "")


async def test_an_event_due_in_the_future_is_skipped(world: World) -> None:
    event = await add_event(world, after=timedelta(hours=1))
    assert await processor_for(world).process_batch() == 0
    await world.db.refresh(event)
    assert event.status == "pending" and event.attempt_count == 0


async def test_a_delivered_event_is_never_delivered_twice(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    processor = processor_for(world)
    sent = AsyncMock()
    monkeypatch.setitem(processor.handlers, "whatsapp_message", sent)
    await add_event(world)
    await processor.process_batch()
    await processor.process_batch()
    assert sent.await_count == 1


async def test_the_poll_takes_rows_with_for_update_skip_locked(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two workers must never take the same event: the select locks the row and skips the ones another worker holds."""
    seen: list[str] = []
    original = world.db.execute

    async def spy(statement: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(str(statement.compile(dialect=postgresql.dialect())) if hasattr(statement, "compile") else str(statement))
        return await original(statement, *args, **kwargs)

    monkeypatch.setattr(world.db, "execute", spy)
    await processor_for(world)._take(world.db)
    assert any("FROM outbox_events" in sql and "FOR UPDATE SKIP LOCKED" in sql and "status" in sql for sql in seen)


async def test_a_row_another_worker_holds_is_skipped_not_waited_for(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mock of concurrent access: when the database skips the locked row, the processor finds nothing and delivers nothing."""
    event = await add_event(world)
    processor = processor_for(world)
    handler = AsyncMock()
    monkeypatch.setitem(processor.handlers, "whatsapp_message", handler)
    monkeypatch.setattr(processor, "_take", AsyncMock(return_value=None))  # what SKIP LOCKED returns for a row held elsewhere
    assert await processor.process_batch() == 0
    handler.assert_not_awaited()
    await world.db.refresh(event)
    assert event.status == "pending"


async def test_the_batch_size_limits_one_pass(world: World) -> None:
    for _ in range(5):
        await add_event(world)
    assert await processor_for(world, batch_size=2).process_batch() == 2
    pending = (await world.db.execute(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.organization_id == world.org_id, OutboxEvent.status == "pending"))).scalar_one()
    assert pending == 3


async def test_the_oldest_due_event_goes_first(world: World) -> None:
    order: list[str] = []
    processor = processor_for(world)

    async def record(db: AsyncSession, event: OutboxEvent) -> None:
        order.append(event.payload["n"])

    processor.handlers["whatsapp_message"] = record
    await add_event(world, after=timedelta(seconds=-10), n="second")
    await add_event(world, after=timedelta(seconds=-60), n="first")
    await processor.process_batch()
    assert order == ["first", "second"]


async def test_a_resume_workflow_event_calls_resume_after_delay(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    resume = AsyncMock(return_value=None)
    monkeypatch.setattr(workflow_engine, "resume_after_delay", resume)
    execution_id = uuid.uuid4()
    event = await add_event(world, "resume_workflow", execution_id=str(execution_id), node_id="wait")
    await processor_for(world).process_batch()
    await world.db.refresh(event)
    assert event.status == "delivered"
    resume.assert_awaited_once()
    assert resume.await_args.args[1:] == (execution_id, "wait")


async def test_a_workflow_start_event_runs_the_execution(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    run = AsyncMock(return_value="completed")
    monkeypatch.setattr(engine, "run_execution", run)
    execution_id = uuid.uuid4()
    await add_event(world, "workflow.start", execution_id=str(execution_id))
    await processor_for(world).process_batch()
    assert run.await_args.args[0] == execution_id


async def test_the_outbox_alone_carries_an_execution_from_trigger_to_waiting_and_through_a_delay(world: World, clock: Clock) -> None:
    """No background task, no API: the outbox processor starts the execution, waits out the delay, and finishes it."""
    await world.definition(GRAPH_DELAY)
    inquiry = await world.inquiry()
    execution = await workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {"inquiry_id": str(inquiry.id), "customer_phone": "+21655123456"}, "k-outbox", inquiry.id)
    await world.db.commit()
    assert execution is not None
    clock.advance(5)  # the event was written a moment after the clock was set
    processor = processor_for(world, clock)
    await processor.run_once()  # workflow.start
    await world.db.refresh(execution)
    assert execution.status == "running" and execution.current_node_id == "wait"
    clock.advance(3601)
    await processor.run_once()  # resume_workflow (the delay is over)
    await world.db.refresh(execution)
    assert execution.status == "completed"
    clock.advance(1)
    await processor.run_once()  # the reminder queued by the last node
    reminders = [e for e in await world.outbox("whatsapp_message")]
    assert len(reminders) == 1 and reminders[0].status == "delivered"


async def test_run_once_also_sweeps_the_workflows(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    sweep = AsyncMock(return_value={"resumed": 0, "timed_out": 0})
    monkeypatch.setattr(engine, "sweep_workflows", sweep)
    await processor_for(world).run_once()
    sweep.assert_awaited_once()


async def test_the_backoff_doubles() -> None:
    assert [backoff_seconds(n) for n in (1, 2, 3)] == [30, 60, 120]


# ================================================================== the routes
def wf(org: str) -> str:
    return f"/api/v1/organizations/{org}/workflows"


async def add_member(db: AsyncSession, client: httpx.AsyncClient, org: Account, role: str) -> Account:
    member = await register(client)
    db.add(Membership(organization_id=uuid.UUID(org.org_id), user_id=uuid.UUID(member.user_id), role=role))
    await db.flush()
    return member


async def api_world(db: AsyncSession, client: httpx.AsyncClient) -> tuple[Account, World]:
    owner = await register(client)
    return owner, await build_world(db, uuid.UUID(owner.org_id))


DEFINITION_BODY = {"name": "VIP flow", "trigger_type": "inquiry_created", "definition": GRAPH_VIP}


async def test_an_admin_creates_a_definition(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    admin = await add_member(db_session, api, owner, "admin")
    r = await api.post(f"{wf(owner.org_id)}/definitions", headers=admin.headers, json=DEFINITION_BODY)
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["name"], body["trigger_type"], body["status"], body["version"]) == ("VIP flow", "inquiry_created", "active", 1)
    assert body["definition"]["start_node"] == "start"
    logged = (await db_session.execute(select(AuditLog).where(AuditLog.action == "workflow.definition.created", AuditLog.resource_id == body["id"]))).scalars().all()
    assert len(logged) == 1


@pytest.mark.parametrize("role", ["viewer", "operator"])
async def test_a_member_below_admin_cannot_create_a_definition(api: httpx.AsyncClient, db_session: AsyncSession, role: str) -> None:
    owner = await register(api)
    member = await add_member(db_session, api, owner, role)
    assert (await api.post(f"{wf(owner.org_id)}/definitions", headers=member.headers, json=DEFINITION_BODY)).status_code == 403


async def test_a_definition_needs_a_valid_graph_and_a_known_trigger(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    broken = {"name": "x", "trigger_type": "inquiry_created", "definition": {"nodes": {"a": {"type": "trigger", "next_node": "ghost"}}}}
    r = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=broken)
    assert r.status_code == 422 and any("ghost" in message for message in r.json()["detail"])
    assert (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json={**DEFINITION_BODY, "trigger_type": "full_moon"})).status_code == 422
    assert (await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json={**DEFINITION_BODY, "name": "  "})).status_code == 422


async def test_the_same_name_again_is_the_next_version(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    first = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=DEFINITION_BODY)
    second = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=DEFINITION_BODY)
    assert (first.json()["version"], second.json()["version"]) == (1, 2)


async def test_definitions_are_listed_for_the_callers_organization_only(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    await api.post(f"{wf(a.org_id)}/definitions", headers=a.headers, json={**DEFINITION_BODY, "name": "A flow"})
    await api.post(f"{wf(b.org_id)}/definitions", headers=b.headers, json={**DEFINITION_BODY, "name": "B flow"})
    names_a = [d["name"] for d in (await api.get(f"{wf(a.org_id)}/definitions", headers=a.headers)).json()]
    assert names_a == ["A flow"]
    assert (await api.get(f"{wf(a.org_id)}/definitions", headers=b.headers)).status_code == 403  # B is not a member of A


async def test_a_viewer_cannot_read_workflows(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer = await add_member(db_session, api, owner, "viewer")
    for path in ("definitions", "executions", "approvals/pending"):
        assert (await api.get(f"{wf(owner.org_id)}/{path}", headers=viewer.headers)).status_code == 403


async def test_the_routes_need_a_token(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    assert (await api.get(f"{wf(owner.org_id)}/executions")).status_code == 401
    assert (await api.post(f"{wf(owner.org_id)}/approvals/{uuid.uuid4()}/decide", json={"decision": "approved"})).status_code == 401


async def test_no_executions_is_an_empty_list(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    r = await api.get(f"{wf(owner.org_id)}/executions", headers=owner.headers)
    assert r.status_code == 200 and r.json() == []


async def test_a_triggered_execution_is_listed_with_its_step_count(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    execution, _ = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    rows = (await api.get(f"{wf(owner.org_id)}/executions", headers=owner.headers)).json()
    assert [r["id"] for r in rows] == [str(execution.id)]
    assert (rows[0]["status"], rows[0]["current_node_id"], rows[0]["step_count"], rows[0]["workflow_name"]) == ("waiting_human", "human_review", 3, "Test flow")


async def test_executions_can_be_filtered_by_status_and_paged(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})  # waiting_human
    await world.start(GRAPH_VIP, payload={"customer_tier": "vip"}, key="k-second", inquiry=await world.inquiry())  # completed
    url = f"{wf(owner.org_id)}/executions"
    assert len((await api.get(url, headers=owner.headers)).json()) == 2
    assert [r["status"] for r in (await api.get(url, params={"status": "waiting_human"}, headers=owner.headers)).json()] == ["waiting_human"]
    assert [r["status"] for r in (await api.get(url, params={"status": "completed"}, headers=owner.headers)).json()] == ["completed"]
    assert len((await api.get(url, params={"limit": 1}, headers=owner.headers)).json()) == 1
    assert len((await api.get(url, params={"limit": 1, "offset": 1}, headers=owner.headers)).json()) == 1
    assert (await api.get(url, params={"status": "bogus"}, headers=owner.headers)).status_code == 422
    assert (await api.get(url, params={"limit": 0}, headers=owner.headers)).status_code == 422


async def test_executions_of_another_organization_are_never_listed_or_shown(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, world_a = await api_world(db_session, api)
    b = await register(api)
    execution, _ = await world_a.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    assert (await api.get(f"{wf(b.org_id)}/executions", headers=b.headers)).json() == []
    assert (await api.get(f"{wf(b.org_id)}/executions/{execution.id}", headers=b.headers)).status_code == 404  # inside B's own path: not found
    assert (await api.get(f"{wf(a.org_id)}/executions/{execution.id}", headers=b.headers)).status_code == 403  # in A's path: not a member


async def test_the_execution_detail_has_its_steps_and_pending_approval(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    r = await api.get(f"{wf(owner.org_id)}/executions/{execution.id}", headers=owner.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [s["node_id"] for s in body["steps"]] == ["start", "check_vip", "human_review"]
    assert [s["status"] for s in body["steps"]][:2] == ["completed", "completed"] and body["steps"][0]["duration_ms"] is not None
    assert len(body["approvals"]) == 1 and body["pending_approval"]["inquiry"]["id"] == str(inquiry.id)
    assert body["pending_approval"]["inquiry"]["customer_name"] == "Ahmed Dridi" and body["pending_approval"]["inquiry"]["callback_time"] == "demain matin"
    assert (await api.get(f"{wf(owner.org_id)}/executions/{uuid.uuid4()}", headers=owner.headers)).status_code == 404


async def test_pending_approvals_are_the_organizations_own(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, world_a = await api_world(db_session, api)
    b, world_b = await api_world(db_session, api)
    await world_a.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    await world_b.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    await world_b.start(GRAPH_VIP, payload={"customer_tier": "regular"}, key="k-b2", inquiry=await world_b.inquiry())
    rows_a = (await api.get(f"{wf(a.org_id)}/approvals/pending", headers=a.headers)).json()
    rows_b = (await api.get(f"{wf(b.org_id)}/approvals/pending", headers=b.headers)).json()
    assert (len(rows_a), len(rows_b)) == (1, 2)
    assert rows_a[0]["workflow_name"] == "Test flow" and rows_a[0]["node_id"] == "human_review" and rows_a[0]["inquiry"]["destination"] == "Sousse"
    assert {r["id"] for r in rows_a}.isdisjoint({r["id"] for r in rows_b})


async def test_a_decided_approval_leaves_the_pending_list(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.start(GRAPH_VIP, payload={"customer_tier": "vip"})  # no approval at all
    assert (await api.get(f"{wf(owner.org_id)}/approvals/pending", headers=owner.headers)).json() == []


async def pending_id(api: httpx.AsyncClient, owner: Account) -> str:
    return (await api.get(f"{wf(owner.org_id)}/approvals/pending", headers=owner.headers)).json()[0]["id"]


async def test_approving_stores_the_decision_and_finishes_the_execution(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    approval_id = await pending_id(api, owner)
    r = await api.post(f"{wf(owner.org_id)}/approvals/{approval_id}/decide", headers=owner.headers, json={"decision": "approved", "notes": "welcome"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["decision"] == "approved" and body["decided_by"] == owner.user_id and body["notes"] == "welcome" and body["decided_at"]
    await db_session.refresh(execution)
    await db_session.refresh(inquiry)
    assert execution.status == "completed" and inquiry.status == InquiryStatusEnum.APPROVED and inquiry.approved_by == "Test User"
    audited = (await db_session.execute(select(AuditLog).where(AuditLog.action == "workflow.approval.approved"))).scalars().all()
    assert any(str(a.resource_id) == approval_id for a in audited)


async def test_rejecting_updates_the_execution_and_the_inquiry(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    r = await api.post(f"{wf(owner.org_id)}/approvals/{await pending_id(api, owner)}/decide", headers=owner.headers, json={"decision": "rejected", "notes": "full"})
    assert r.status_code == 200 and r.json()["decision"] == "rejected"
    await db_session.refresh(execution)
    await db_session.refresh(inquiry)
    assert execution.status == "completed" and inquiry.status == InquiryStatusEnum.REJECTED
    assert [e.payload["template"] for e in await world.outbox("whatsapp_message")] == ["booking_rejected"]


async def test_deciding_twice_is_a_conflict(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    approval_id = await pending_id(api, owner)
    url = f"{wf(owner.org_id)}/approvals/{approval_id}/decide"
    assert (await api.post(url, headers=owner.headers, json={"decision": "approved"})).status_code == 200
    assert (await api.post(url, headers=owner.headers, json={"decision": "rejected"})).status_code == 409


async def test_a_bad_decision_is_refused(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    url = f"{wf(owner.org_id)}/approvals/{await pending_id(api, owner)}/decide"
    for body in ({"decision": "maybe"}, {}, {"decision": "approved", "notes": "x" * 3000}):
        assert (await api.post(url, headers=owner.headers, json=body)).status_code == 422


async def test_an_operator_decides_but_a_viewer_cannot(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    viewer = await add_member(db_session, api, owner, "viewer")
    operator = await add_member(db_session, api, owner, "operator")
    await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    url = f"{wf(owner.org_id)}/approvals/{await pending_id(api, owner)}/decide"
    assert (await api.post(url, headers=viewer.headers, json={"decision": "approved"})).status_code == 403
    assert (await api.post(url, headers=operator.headers, json={"decision": "approved"})).status_code == 200


async def test_deciding_for_another_organization_is_refused(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, world_a = await api_world(db_session, api)
    b = await register(api)
    execution, inquiry = await world_a.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    approval_id = await pending_id(api, a)
    # B names A's organization: B is not a member there
    assert (await api.post(f"{wf(a.org_id)}/approvals/{approval_id}/decide", headers=b.headers, json={"decision": "approved"})).status_code == 403
    # B names its own organization with A's approval id: it does not exist there
    assert (await api.post(f"{wf(b.org_id)}/approvals/{approval_id}/decide", headers=b.headers, json={"decision": "approved"})).status_code == 404
    await db_session.refresh(execution)
    await db_session.refresh(inquiry)
    assert execution.status == "waiting_human" and inquiry.status == InquiryStatusEnum.PENDING_APPROVAL  # nothing happened


async def test_an_unknown_approval_is_not_found(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    r = await api.post(f"{wf(owner.org_id)}/approvals/{uuid.uuid4()}/decide", headers=owner.headers, json={"decision": "approved"})
    assert r.status_code == 404


async def test_approving_starts_the_inquiry_approved_workflow(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.definition(GRAPH_END, trigger="inquiry_approved", name="after approval")
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    r = await api.post(f"{wf(owner.org_id)}/approvals/{await pending_id(api, owner)}/decide", headers=owner.headers, json={"decision": "approved"})
    assert r.status_code == 200
    follow_up = (await db_session.execute(select(WorkflowExecution).where(WorkflowExecution.idempotency_key == f"inquiry_approved:{inquiry.id}"))).scalar_one()
    assert follow_up.id != execution.id and follow_up.inquiry_id == inquiry.id


async def test_rejecting_does_not_start_the_inquiry_approved_workflow(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.definition(GRAPH_END, trigger="inquiry_approved", name="after approval")
    _, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    await api.post(f"{wf(owner.org_id)}/approvals/{await pending_id(api, owner)}/decide", headers=owner.headers, json={"decision": "rejected"})
    assert (await db_session.execute(select(WorkflowExecution).where(WorkflowExecution.idempotency_key == f"inquiry_approved:{inquiry.id}"))).scalar_one_or_none() is None


async def test_happy_path_define_trigger_approve_complete(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    """Create the definition through the API, let an inquiry trigger it, approve it through the API: the execution ends completed."""
    owner, world = await api_world(db_session, api)
    created = await api.post(f"{wf(owner.org_id)}/definitions", headers=owner.headers, json=DEFINITION_BODY)
    assert created.status_code == 201
    inquiry = await world.inquiry()
    await _start_workflow(db_session, world.org_id, inquiry, "hotel_inquiry")  # what recording an inquiry does
    await db_session.commit()
    execution = (await db_session.execute(select(WorkflowExecution).where(WorkflowExecution.inquiry_id == inquiry.id))).scalar_one()
    assert execution.status == "running"
    await engine.run_execution(execution.id, session_factory=factory_for(db_session))  # what the background task does after the commit
    await db_session.refresh(execution)
    assert execution.status == "waiting_human"
    listed = (await api.get(f"{wf(owner.org_id)}/approvals/pending", headers=owner.headers)).json()
    assert [row["inquiry"]["id"] for row in listed] == [str(inquiry.id)]
    decided = await api.post(f"{wf(owner.org_id)}/approvals/{listed[0]['id']}/decide", headers=owner.headers, json={"decision": "approved"})
    assert decided.status_code == 200
    await db_session.refresh(execution)
    detail = (await api.get(f"{wf(owner.org_id)}/executions/{execution.id}", headers=owner.headers)).json()
    assert detail["status"] == "completed" and [s["node_id"] for s in detail["steps"]][-2:] == ["send_confirm", "end"]
    assert (await api.get(f"{wf(owner.org_id)}/approvals/pending", headers=owner.headers)).json() == []


# ================================================================== recording an inquiry starts its workflow
async def test_recording_an_inquiry_with_a_matching_workflow_triggers_an_execution(world: World) -> None:
    await world.definition(GRAPH_VIP)
    inquiry = await world.inquiry()
    await _start_workflow(world.db, world.org_id, inquiry, "hotel_inquiry")
    execution = (await world.db.execute(select(WorkflowExecution).where(WorkflowExecution.idempotency_key == f"inquiry_created:{inquiry.id}"))).scalar_one()
    assert execution.trigger_payload["inquiry_id"] == str(inquiry.id) and execution.trigger_payload["intent"] == "hotel_inquiry"
    assert execution.trigger_payload["customer_phone"] == "+21655123456" and execution.inquiry_id == inquiry.id and execution.organization_id == world.org_id
    assert world.db.info.get(engine.PENDING_RUNS_KEY) == [execution.id]  # to be started once the request's transaction is committed


async def test_recording_an_inquiry_twice_starts_one_execution(world: World) -> None:
    await world.definition(GRAPH_VIP)
    inquiry = await world.inquiry()
    await _start_workflow(world.db, world.org_id, inquiry, "hotel_inquiry")
    await _start_workflow(world.db, world.org_id, inquiry, "hotel_inquiry")
    count = (await world.db.execute(select(func.count()).select_from(WorkflowExecution).where(WorkflowExecution.inquiry_id == inquiry.id))).scalar_one()
    assert count == 1


async def test_with_no_workflow_configured_the_inquiry_is_recorded_without_a_problem(world: World) -> None:
    inquiry = await world.inquiry()
    await _start_workflow(world.db, world.org_id, inquiry, "hotel_inquiry")  # returns quietly
    assert (await world.db.execute(select(func.count()).select_from(WorkflowExecution).where(WorkflowExecution.organization_id == world.org_id))).scalar_one() == 0
    assert (await world.db.get(Inquiry, inquiry.id)) is not None


async def test_a_workflow_failure_never_breaks_the_inquiry(world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    await world.definition(GRAPH_VIP)
    monkeypatch.setattr(workflow_engine, "trigger_workflow", AsyncMock(side_effect=RuntimeError("engine down")))
    inquiry = await world.inquiry()
    with caplog.at_level(logging.ERROR):
        await _start_workflow(world.db, world.org_id, inquiry, "hotel_inquiry")  # no exception
    assert "Could not start the inquiry workflow" in caplog.text
    await world.db.flush()  # the session is still usable
    assert (await world.db.get(Inquiry, inquiry.id)) is not None


async def test_the_agents_flight_inquiry_starts_the_workflow_end_to_end(world: World) -> None:
    await world.definition(GRAPH_VIP)
    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: None)
    entities = EntityResult(origin="tunis", flight_destination="raw:Paris", destinations=["tunis", "raw:Paris"], travelers=2, phone="+21655123456")
    result = await tools.execute("flight_inquiry", entities, str(world.conversation_id), world.db, message="vol Tunis Paris", org_id=world.org_id)
    assert result.success and result.data["status"] == "recorded"
    inquiry = (await world.db.execute(select(Inquiry).where(Inquiry.id == uuid.UUID(result.data["inquiry_id"])))).scalar_one()
    execution = (await world.db.execute(select(WorkflowExecution).where(WorkflowExecution.inquiry_id == inquiry.id))).scalar_one()
    assert execution.trigger_payload["intent"] == "flight_inquiry" and inquiry.workflow_execution_id == execution.id


async def test_approving_through_the_dashboard_decides_the_waiting_workflow(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    r = await api.patch(f"/api/v1/inquiries/{inquiry.id}/approve", headers=owner.org_headers, json={"notes": "ok"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved"
    await db_session.refresh(execution)
    approval = (await db_session.execute(select(WorkflowApproval).where(WorkflowApproval.execution_id == execution.id))).scalar_one()
    assert execution.status == "completed" and approval.decision == "approved"  # the same approval, not a second one
    assert [e.payload["template"] for e in await world.outbox("whatsapp_message")] == ["booking_confirmed"]


async def test_approving_through_the_dashboard_starts_the_inquiry_approved_workflow(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    await world.definition(GRAPH_END, trigger="inquiry_approved", name="after approval")
    inquiry = await world.inquiry()  # an inquiry with no workflow of its own: the plain approval
    r = await api.patch(f"/api/v1/inquiries/{inquiry.id}/approve", headers=owner.org_headers, json={})
    assert r.status_code == 200, r.text
    follow_up = (await db_session.execute(select(WorkflowExecution).where(WorkflowExecution.idempotency_key == f"inquiry_approved:{inquiry.id}"))).scalar_one()
    assert follow_up.trigger_payload["inquiry_id"] == str(inquiry.id)


async def test_rejecting_through_the_dashboard_decides_the_waiting_workflow(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    execution, inquiry = await world.start(GRAPH_VIP, payload={"customer_tier": "regular"})
    r = await api.patch(f"/api/v1/inquiries/{inquiry.id}/reject", headers=owner.org_headers, json={})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    await db_session.refresh(execution)
    assert execution.status == "completed"


async def test_a_dashboard_approval_of_an_inquiry_without_a_workflow_works_as_before(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner, world = await api_world(db_session, api)
    inquiry = await world.inquiry()
    r = await api.patch(f"/api/v1/inquiries/{inquiry.id}/approve", headers=owner.org_headers, json={})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["whatsapp"] == "not_configured"
