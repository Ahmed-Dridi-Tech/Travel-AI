"""Rihla Flow: a small durable workflow engine on PostgreSQL.

A *definition* is a graph of nodes (trigger, condition, action, human_approval, delay, end). Triggering it creates an
*execution*; the engine walks the graph one node at a time and records every node as a *step*. Everything that matters is in the
database, so a crash loses nothing: the sweeper (app/workers/workflow_sweeper.py) finds the execution again and the engine
continues where it stopped.

Guarantees
- A node's step is written as `running` and committed BEFORE its handler is called, and its result (step `completed`, the context,
  and the next node) is committed in ONE transaction. A completed step is never run again.
- A step found `running` when an execution resumes means the process died inside the handler. Idempotent actions are run again;
  an action that sends something (a WhatsApp message) is NOT: the step is failed and the execution is failed with a clear message
  rather than risk sending twice.
- A handler that raises is retried with a back-off; after MAX_FAILURES failures the execution is `failed`.
- Only one worker advances an execution at a time: it takes a lease (`next_retry_at`) under SELECT ... FOR UPDATE SKIP LOCKED.
- Triggering is idempotent: the same idempotency key never creates a second execution.
- A human_approval node parks the execution (`waiting_human`) until resume_after_approval() records the decision (or the sweeper
  records a timeout)."""

import json
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    Inquiry,
    InquiryStatusEnum,
    OutboxEvent,
    WorkflowApproval,
    WorkflowDefinition,
    WorkflowExecution,
    WorkflowStep,
)
from app.database.models.base import utcnow
from app.services import workflow_actions
from app.services.billing_service import BillingService, UsageLimitExceeded
from app.services.errors import ConflictError, NotFoundError
from app.services.usage_service import UsageService
from app.services.workflow_actions import PermanentError
from app.services.workflow_graph import InvalidGraph, first_node_id, validate_graph
from app.workers import tasks

logger = logging.getLogger(__name__)

LEASE_SECONDS = 120  # how long a worker owns a running execution before the sweeper may take it over
MAX_FAILURES = 3  # failures of one execution before it is `failed`
BACKOFF_BASE_SECONDS = 30  # 30 s, 60 s, 120 s...
MAX_NODES_PER_RUN = 200  # a graph that loops forever stops here instead of spinning
PENDING_RUNS_KEY = "workflow_runs_to_start"  # session.info: executions created in this transaction, started once it is committed

AWAITING = (InquiryStatusEnum.PENDING_APPROVAL, InquiryStatusEnum.PENDING)


class WorkflowLimitError(Exception):
    """The organization has used up the workflow runs of its plan this month. The message names the limit that was hit, never the numbers."""


def _now() -> datetime:
    """The current time (a function so tests can move the clock)."""
    return utcnow()


@dataclass
class ActionContext:
    """What an action handler gets: the database session, the organization, the execution and its accumulated context."""

    db: AsyncSession
    org_id: uuid.UUID
    execution: WorkflowExecution
    step: WorkflowStep | None
    data: dict[str, Any] = field(default_factory=dict)  # {"trigger": payload, "<node id>": that node's output, ...}

    def get(self, path: str, default: Any = None) -> Any:
        found, value = resolve_path(self.data, path)
        return value if found else default


# ------------------------------------------------------------------ conditions
_TOKEN = re.compile(r"[^.\[\]]+|\[\d+\]")
_EXPRESSION = re.compile(r"^\s*(\S+?)\s*(==|!=|>=|<=|>|<|\bnot in\b|\bin\b|\bcontains\b)\s*(.+?)\s*$")
_OPS = {"==": "eq", "!=": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte", "in": "in", "not in": "not_in", "contains": "contains"}


def resolve_path(data: Any, path: str) -> tuple[bool, Any]:
    """(found, value) for a dotted path with optional list indexes: `trigger.travelers`, `$.create_inquiry.items[0].id`."""
    path = path.strip()
    if path.startswith("$"):
        path = path[1:].lstrip(".")
    current = data
    for token in _TOKEN.findall(path):
        if token.startswith("["):
            index = int(token[1:-1])
            if not isinstance(current, list) or index >= len(current):
                return False, None
            current = current[index]
        elif isinstance(current, dict) and token in current:
            current = current[token]
        else:
            return False, None
    return True, current


def _literal(text: str) -> Any:
    """A JSON value, a list written with single quotes (['vip', 'gold']), or bare/quoted text. Parsed, never evaluated."""
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    if text.startswith("[") and text.endswith("]"):
        try:
            return json.loads(text.replace("'", '"'))
        except ValueError:
            pass
    return text.strip("'\"")


def condition_namespace(execution: WorkflowExecution) -> dict[str, Any]:
    """What a condition can read: `trigger.x` and `<node id>.x` as before, and `context.x` = the trigger's fields and the outputs of the
    nodes so far (so `context.customer_tier == 'vip'` works for a payload {"customer_tier": "vip"})."""
    context = execution.context or {}
    return {**context, "context": {**(execution.trigger_payload or {}), **context}}


def _compare(op: str, left: Any, right: Any) -> bool:
    try:
        if op == "eq":
            return left == right
        if op == "ne":
            return left != right
        if op == "gt":
            return left > right
        if op == "gte":
            return left >= right
        if op == "lt":
            return left < right
        if op == "lte":
            return left <= right
        if op == "in":
            return left in right
        if op == "not_in":
            return left not in right
        if op == "contains":
            return right in left
    except TypeError:  # comparing a number with a string, None with a number...
        return False
    raise PermanentError(f"unknown operator {op!r}")


def evaluate_condition(node: dict[str, Any], context: dict[str, Any]) -> bool:
    """A condition node's expression against the context. Either a dict {"path", "op", "value"} (ops: eq ne gt gte lt lte in not_in
    contains exists not_exists truthy) or a string such as `trigger.travelers > 2` or `$.trigger.destination == 'Paris'`."""
    expression = node.get("expression")
    if isinstance(expression, str):
        match = _EXPRESSION.match(expression)
        if match:
            expression = {"path": match.group(1), "op": _OPS[match.group(2)], "value": _literal(match.group(3))}
        else:
            expression = {"path": expression, "op": "truthy"}
    if not isinstance(expression, dict) or "path" not in expression:
        raise PermanentError(f"condition {node.get('id')!r} has no usable expression")
    found, value = resolve_path(context, expression["path"])
    op = expression.get("op", "truthy")
    if op == "exists":
        return found
    if op == "not_exists":
        return not found
    if op == "truthy":
        return bool(found and value)
    return found and _compare(op, value, expression.get("value"))


# ------------------------------------------------------------------ the graph
def _target(node: dict[str, Any], step: WorkflowStep) -> str | None:
    """The node that follows `node`, given how its step ended."""
    kind = node["type"]
    if kind == "end":
        return None
    if kind == "condition":
        return node["on_true"] if step.output_data.get("result") else node["on_false"]
    if kind == "human_approval":
        path = step.output_data.get("path", "rejected")
        return node.get(f"on_{path}") or node["on_rejected"]  # a timeout without its own branch is a rejection
    return node["next"]


async def _load_definition(db: AsyncSession, execution: WorkflowExecution) -> tuple[WorkflowDefinition, dict[str, dict[str, Any]]]:
    definition = await db.get(WorkflowDefinition, execution.workflow_definition_id)
    if definition is None:
        raise PermanentError("the workflow definition no longer exists")
    try:
        return definition, validate_graph(definition.definition)
    except InvalidGraph as exc:
        raise PermanentError(f"the workflow definition is invalid: {exc}") from exc


async def _step_for(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any]) -> WorkflowStep:
    """The step to work on for `node`: the unfinished one, the just-completed one when the execution was restarted right after it
    (never run again), or a new one (first visit, or a later visit through a loop)."""
    latest = (
        await db.execute(select(WorkflowStep).where(WorkflowStep.execution_id == execution.id).order_by(WorkflowStep.created_at.desc()).limit(1))
    ).scalar_one_or_none()
    if latest is not None and latest.node_id == node["id"]:
        return latest
    step = WorkflowStep(execution_id=execution.id, organization_id=execution.organization_id, node_id=node["id"], node_type=node["type"], status="pending")
    db.add(step)
    await db.flush()
    return step


# ------------------------------------------------------------------ triggering
async def trigger_workflow(
    db: AsyncSession, org_id: uuid.UUID, trigger_type: str, payload: dict[str, Any], idempotency_key: str, inquiry_id: uuid.UUID | None = None,
) -> WorkflowExecution | None:
    """Creates the execution for the organization's active workflow of this trigger type, or returns the one this idempotency key
    already created. None when the organization has no active workflow (the caller keeps its old behaviour).

    The execution and a `workflow.start` outbox event are written in the caller's transaction: if it commits, the execution
    exists and will be started (right after the commit by start_pending_runs, or by the outbox processor if that never happens)."""
    existing = await _by_key(db, idempotency_key)
    if existing is not None:
        return existing
    definition = (
        await db.execute(
            select(WorkflowDefinition)
            .where(WorkflowDefinition.organization_id == org_id, WorkflowDefinition.trigger_type == trigger_type, WorkflowDefinition.status == "active")
            .order_by(WorkflowDefinition.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if definition is None:
        return None
    try:
        await BillingService.enforce_limit(db, org_id, "workflow_execution")  # before the run exists, not after
    except UsageLimitExceeded as exc:
        raise WorkflowLimitError(f"Workflow limit exceeded: {exc}") from exc
    try:
        first = first_node_id(definition.definition)
    except (StopIteration, KeyError, TypeError):  # a broken definition: the run fails with a clear message instead
        first = None
    execution = WorkflowExecution(
        workflow_definition_id=definition.id, organization_id=org_id, inquiry_id=inquiry_id, trigger_payload=payload, status="running",
        current_node_id=first, context={"trigger": payload}, idempotency_key=idempotency_key, started_at=_now(),
    )
    try:
        async with db.begin_nested():  # two triggers racing on one key: the loser meets the unique index here, not as a 500
            db.add(execution)
            await db.flush()
    except IntegrityError:
        return await _by_key(db, idempotency_key)
    db.add(OutboxEvent(organization_id=org_id, event_type="workflow.start", payload={"execution_id": str(execution.id)}))
    await UsageService.record(db, org_id, "workflow_execution", 1, metadata={"trigger": trigger_type, "workflow": definition.name})  # a run that exists counts once
    if inquiry_id is not None:
        inquiry = await db.get(Inquiry, inquiry_id)
        if inquiry is not None and inquiry.org_id == org_id and inquiry.workflow_execution_id is None:  # the first run owns the inquiry
            inquiry.workflow_execution_id = execution.id
    await db.flush()
    db.info.setdefault(PENDING_RUNS_KEY, []).append(execution.id)
    return execution


async def _by_key(db: AsyncSession, key: str) -> WorkflowExecution | None:
    return (await db.execute(select(WorkflowExecution).where(WorkflowExecution.idempotency_key == key))).scalar_one_or_none()


def start_pending_runs(db: AsyncSession) -> int:
    """Starts, in the background, the executions this session created. Call it AFTER the transaction is committed."""
    ids = db.info.pop(PENDING_RUNS_KEY, [])
    for execution_id in ids:
        tasks.spawn(run_execution(execution_id))
    return len(ids)


# ------------------------------------------------------------------ running
def _default_factory():  # type: ignore[no-untyped-def]
    from app.database.session import AsyncSessionLocal

    return AsyncSessionLocal()


async def run_execution(execution_id: uuid.UUID, *, session_factory: Callable[[], Any] | None = None) -> str | None:
    """Takes the execution (if it is `running` and nobody else holds it) and walks it until it pauses, waits or ends. Returns its
    status, or None when there was nothing to do. Never raises: a failure is recorded on the execution."""
    factory = session_factory or _default_factory
    try:
        async with factory() as db:
            execution = await _claim(db, execution_id)
            if execution is None:
                return None
            await advance(db, execution)
            return execution.status
    except Exception:  # noqa: BLE001 - the lease expires and the sweeper tries again
        logger.exception("Workflow execution %s could not be run", execution_id)
        return None


async def _claim(db: AsyncSession, execution_id: uuid.UUID) -> WorkflowExecution | None:
    """Locks the row (skipping it if another worker has it), checks it is due, and takes the lease."""
    now = _now()
    execution = (
        await db.execute(select(WorkflowExecution).where(WorkflowExecution.id == execution_id).with_for_update(skip_locked=True))
    ).scalar_one_or_none()
    if execution is None or execution.status != "running" or (execution.next_retry_at is not None and execution.next_retry_at > now):
        await db.rollback()
        return None
    execution.next_retry_at = now + timedelta(seconds=LEASE_SECONDS)
    await db.commit()
    return execution


async def advance(db: AsyncSession, execution: WorkflowExecution) -> None:
    """Walks the graph from the execution's current node. The caller holds the lease. A finished execution (completed, failed,
    cancelled) is never walked again: whatever called this late changes nothing."""
    if execution.status in ("completed", "failed", "cancelled"):
        return
    try:
        definition, nodes = await _load_definition(db, execution)
    except PermanentError as exc:
        await _fail(db, execution, str(exc), permanent=True)
        return
    node_id: str | None = execution.current_node_id or first_node_id(definition.definition)
    for _ in range(MAX_NODES_PER_RUN):
        node = nodes.get(node_id or "")
        if node is None:
            await _fail(db, execution, f"unknown node {node_id!r}", permanent=True)
            return
        outcome = await _run_node(db, execution, node)
        if outcome is None:  # paused (waiting for a human, a delay, a failure to retry) or finished
            return
        node_id = outcome
    await _fail(db, execution, "the workflow did not finish within the node limit (a loop?)", permanent=True)


async def _begin(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any], step: WorkflowStep) -> None:
    """Writes `running` BEFORE the node does anything, and extends the lease."""
    step.status = "running"
    step.attempt_count += 1
    step.started_at = _now()
    step.error_message = None
    step.input_data = {"params": node.get("params", {})}
    execution.current_node_id = node["id"]
    execution.next_retry_at = _now() + timedelta(seconds=LEASE_SECONDS)
    await db.commit()


async def _complete(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any], step: WorkflowStep, output: dict[str, Any]) -> str | None:
    """Step result, context and the next node in ONE transaction; returns the next node id (None at the end)."""
    step.status, step.output_data, step.completed_at = "completed", output, _now()
    execution.context = {**execution.context, node["id"]: output}
    target = _target(node, step)
    execution.error_message = None
    if target is None:
        execution.status, execution.completed_at, execution.next_retry_at = "completed", _now(), None
        execution.current_node_id = node["id"]
    else:
        execution.current_node_id = target
    await db.commit()
    return target


async def _run_node(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any]) -> str | None:
    step = await _step_for(db, execution, node)
    if step.status == "completed":  # restarted right after this step: it is done, never run it again
        target = _target(node, step)
        if target is None:
            execution.status, execution.completed_at, execution.next_retry_at = "completed", execution.completed_at or _now(), None
            await db.commit()
        else:
            execution.current_node_id = target
            await db.commit()
        return target
    kind = node["type"]

    if kind == "human_approval":
        return await _run_approval(db, execution, node, step)
    if kind == "delay":
        return await _run_delay(db, execution, node, step)

    if kind == "action" and step.status == "running" and node["action"] not in workflow_actions.IDEMPOTENT_ACTIONS:
        # the process died inside a handler that sends something: whether it happened is unknown, so it is not repeated
        step.status, step.error_message = "failed", "interrupted before it finished; not repeated to avoid sending twice"
        await _fail(db, execution, f"step {node['id']!r} was interrupted and cannot be repeated safely", permanent=True)
        return None

    await _begin(db, execution, node, step)
    try:
        async with db.begin_nested():  # what the handler writes is undone if it raises
            output = await _execute(db, execution, node, step)
    except Exception as exc:  # noqa: BLE001 - recorded on the step and the execution
        await db.refresh(execution)
        await db.refresh(step)
        await _record_failure(db, execution, step, exc)
        return None
    return await _complete(db, execution, node, step, output)


async def _execute(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any], step: WorkflowStep) -> dict[str, Any]:
    kind = node["type"]
    if kind == "trigger":
        return {"payload": execution.trigger_payload}
    if kind == "condition":
        return {"result": evaluate_condition(node, condition_namespace(execution))}
    if kind == "end":
        return {}
    if kind == "action":
        handler = workflow_actions.ACTION_HANDLERS.get(node["action"])
        if handler is None:
            raise PermanentError(f"unknown action {node['action']!r}")
        ctx = ActionContext(db=db, org_id=execution.organization_id, execution=execution, step=step, data=dict(execution.context))
        output = await handler(ctx, node.get("params", {}))
        if not isinstance(output, dict):
            raise PermanentError(f"action {node['action']!r} must return a dict")
        return output
    raise PermanentError(f"cannot run a {kind} node here")


async def _run_approval(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any], step: WorkflowStep) -> str | None:
    """Parks the execution until a human decides. Safe to reach twice: the approval row is created once."""
    approval = (await db.execute(select(WorkflowApproval).where(WorkflowApproval.step_id == step.id))).scalar_one_or_none()
    if approval is None:
        await _begin(db, execution, node, step)
        hours = node.get("timeout_hours") or (node["timeout_seconds"] / 3600 if node.get("timeout_seconds") else None)
        inquiry_id = execution.inquiry_id or _uuid_or_none(execution.context.get("trigger", {}).get("inquiry_id"))
        db.add(
            WorkflowApproval(
                execution_id=execution.id, organization_id=execution.organization_id, step_id=step.id, inquiry_id=inquiry_id,
                requested_at=_now(), timeout_at=_now() + timedelta(hours=hours) if hours else None,
            )
        )
    execution.status, execution.next_retry_at = "waiting_human", None
    await db.commit()
    return None


async def _run_delay(db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any], step: WorkflowStep) -> str | None:
    """Waits until `until` (seconds / minutes / hours of params from the first visit). The execution stays `running` with
    next_retry_at = the wake-up time; the sweeper resumes it then."""
    now = _now()
    if step.status != "running":
        params = node.get("params", {})
        seconds = float(params.get("seconds", 0)) + 60 * float(params.get("minutes", 0)) + 3600 * float(params.get("hours", 0))
        await _begin(db, execution, node, step)
        wake_at = now + timedelta(seconds=seconds)
        step.output_data = {"until": wake_at.isoformat()}
        db.add(OutboxEvent(  # the outbox processor resumes the execution when the delay is over (the sweeper is the safety net)
            organization_id=execution.organization_id, event_type="resume_workflow", process_after=wake_at,
            payload={"execution_id": str(execution.id), "node_id": node["id"]},
        ))
    until = datetime.fromisoformat(step.output_data["until"])
    if now >= until:
        return await _complete(db, execution, node, step, {**step.output_data, "waited": True})
    execution.next_retry_at = until
    await db.commit()
    return None


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ failures
async def _record_failure(db: AsyncSession, execution: WorkflowExecution, step: WorkflowStep, exc: Exception) -> None:
    message = f"{type(exc).__name__}: {exc}"[:500]
    logger.warning("Workflow %s step %s failed: %s", execution.id, step.node_id, message)
    step.status, step.error_message, step.completed_at = "failed", message, _now()
    await _fail(db, execution, message, permanent=isinstance(exc, PermanentError))


async def _fail(db: AsyncSession, execution: WorkflowExecution, message: str, *, permanent: bool = False) -> None:
    """One more failure: schedule the retry (30 s, 60 s...) or, after MAX_FAILURES (or at once if it cannot succeed), end `failed`."""
    execution.attempt_count += 1
    execution.error_message = message
    failures = execution.attempt_count - 1  # attempt_count starts at 1 = the first attempt
    if permanent or failures >= MAX_FAILURES:
        execution.status, execution.completed_at, execution.next_retry_at = "failed", _now(), None
    else:
        execution.next_retry_at = _now() + timedelta(seconds=BACKOFF_BASE_SECONDS * 2 ** (failures - 1))
    await db.commit()


# ------------------------------------------------------------------ the human decision
async def resume_after_approval(
    db: AsyncSession,
    execution_id: uuid.UUID,
    decision: str,
    decided_by: uuid.UUID | None = None,
    notes: str | None = None,
    *,
    org_id: uuid.UUID | None = None,
    decided_by_name: str | None = None,
    customer_phone: str | None = None,
    timed_out: bool = False,
) -> WorkflowExecution:
    """Records the decision of the execution's pending approval and continues the workflow (inline: the follow-up nodes, such as the
    customer notification, have run when this returns). `timed_out` follows the node's on_timeout branch (the decision is a
    rejection). NotFoundError for an unknown execution (or another organization's); ConflictError when it is not waiting for a
    decision or the inquiry was already decided."""
    if decision not in ("approved", "rejected"):
        raise ValueError("decision must be 'approved' or 'rejected'")
    stmt = select(WorkflowExecution).where(WorkflowExecution.id == execution_id).with_for_update()
    if org_id is not None:
        stmt = stmt.where(WorkflowExecution.organization_id == org_id)
    execution = (await db.execute(stmt)).scalar_one_or_none()
    if execution is None:
        raise NotFoundError("Workflow execution not found")
    if execution.status != "waiting_human":
        raise ConflictError(f"This workflow is {execution.status}, not waiting for a decision")
    approval = (
        await db.execute(
            select(WorkflowApproval).where(WorkflowApproval.execution_id == execution.id, WorkflowApproval.decided_at.is_(None))
            .order_by(WorkflowApproval.requested_at.desc()).limit(1).with_for_update()
        )
    ).scalar_one_or_none()
    if approval is None:
        raise ConflictError("There is no pending approval")
    step = await db.get(WorkflowStep, approval.step_id)
    definition, nodes = await _load_definition(db, execution)
    now = _now()

    inquiry = await db.get(Inquiry, approval.inquiry_id) if approval.inquiry_id else None
    if inquiry is not None:
        if inquiry.status not in AWAITING:
            raise ConflictError(f"Inquiry is already {inquiry.status.value}")
        inquiry.status = InquiryStatusEnum.APPROVED if decision == "approved" else InquiryStatusEnum.REJECTED
        inquiry.approved_by, inquiry.approved_at, inquiry.approval_notes = decided_by_name, now, notes
        if customer_phone:
            inquiry.customer_phone = customer_phone  # the agent confirmed or corrected the number

    approval.decision, approval.decided_at, approval.decided_by, approval.notes = decision, now, decided_by, notes
    path = "timeout" if timed_out else decision
    step.status, step.completed_at = "completed", now
    step.output_data = {"decision": decision, "path": path, "notes": notes, "decided_by": str(decided_by) if decided_by else None}
    execution.context = {**execution.context, step.node_id: step.output_data}
    execution.current_node_id = _target(nodes[step.node_id], step)
    execution.status, execution.error_message = "running", None
    execution.next_retry_at = now + timedelta(seconds=LEASE_SECONDS)
    await db.commit()  # the decision is saved before anything is sent to anybody
    await advance(db, execution)
    await db.refresh(execution)
    return execution


async def advance_to_decision(db: AsyncSession, execution_id: uuid.UUID) -> WorkflowExecution:
    """Makes sure an execution that was only just triggered has reached its approval node (the approver can be quicker than the
    background start). ConflictError when another worker is still preparing it."""
    execution = await db.get(WorkflowExecution, execution_id)
    if execution is None:
        raise NotFoundError("Workflow execution not found")
    if execution.status == "running":
        claimed = await _claim(db, execution_id)
        if claimed is None:
            raise ConflictError("The workflow is still being prepared, try again in a moment")
        await advance(db, claimed)
        await db.refresh(execution)
    return execution


# ------------------------------------------------------------------ a delay is over
async def resume_after_delay(db: AsyncSession, execution_id: uuid.UUID, node_id: str | None = None) -> WorkflowExecution | None:
    """Continues an execution whose delay node has finished waiting. None when there is nothing to do: the execution is not
    running, is not due yet, is at another node than `node_id` (a stale event), or another worker has it."""
    execution = await _claim(db, execution_id)
    if execution is None:
        return None
    if node_id is not None and execution.current_node_id != node_id:
        execution.next_retry_at = None  # release the lease taken by _claim: this event was for a node the run has already left
        await db.commit()
        return None
    await advance(db, execution)
    return execution


# ------------------------------------------------------------------ the safety net
SWEEP_BATCH = 50


async def sweep_workflows(session_factory: Callable[[], Any] | None = None) -> dict[str, int]:
    """One pass of the safety net, run by the outbox processor: restarts executions whose lease or retry time has passed (a crashed
    worker, a failed step waiting for its back-off, a delay whose outbox event was lost) and rejects approvals whose time ran out.
    Returns how many of each it handled. Never raises."""
    factory = session_factory or _default_factory
    handled = {"resumed": 0, "timed_out": 0}
    try:
        async with factory() as db:
            now = _now()
            due = (
                await db.execute(
                    select(WorkflowExecution.id)
                    .where(WorkflowExecution.status == "running", WorkflowExecution.next_retry_at.is_not(None), WorkflowExecution.next_retry_at <= now)
                    .order_by(WorkflowExecution.next_retry_at).limit(SWEEP_BATCH)
                )
            ).scalars().all()
            expired = (
                await db.execute(
                    select(WorkflowApproval.execution_id)
                    .where(WorkflowApproval.decided_at.is_(None), WorkflowApproval.timeout_at.is_not(None), WorkflowApproval.timeout_at <= now)
                    .limit(SWEEP_BATCH)
                )
            ).scalars().all()
            await db.rollback()
        for execution_id in due:
            if await run_execution(execution_id, session_factory=factory) is not None:
                handled["resumed"] += 1
        for execution_id in expired:
            try:
                async with factory() as db:
                    await resume_after_approval(db, execution_id, "rejected", notes="Délai de traitement dépassé", timed_out=True)
                handled["timed_out"] += 1
            except (ConflictError, NotFoundError):
                continue  # decided in the meantime
    except Exception:  # noqa: BLE001 - the next pass tries again
        logger.exception("Workflow sweep failed")
    return handled


# ------------------------------------------------------------------ the engine as one object
class WorkflowEngine:
    """The functions above behind one object: what the API, the inquiry flow and the outbox processor call."""

    async def trigger_workflow(
        self, db: AsyncSession, org_id: uuid.UUID, trigger_type: str, trigger_payload: dict[str, Any], idempotency_key: str,
        inquiry_id: uuid.UUID | None = None,
    ) -> WorkflowExecution | None:
        """The organization's first active definition for `trigger_type` becomes a new execution (status running, positioned on its
        first node and started right after the caller's commit); the execution this key already created when there is one; None
        when the organization has no active workflow of that type."""
        if inquiry_id is None:
            inquiry_id = workflow_actions._uuid_or_none(trigger_payload.get("inquiry_id"))
        return await trigger_workflow(db, org_id, trigger_type, trigger_payload, idempotency_key, inquiry_id)

    async def _execute_from_node(self, db: AsyncSession, execution: WorkflowExecution, node_id: str) -> None:
        """Walks the graph from `node_id`: trigger nodes are passed through, a condition branches, an action runs and the walk goes on,
        a human_approval node parks the execution (waiting_human), a delay parks it until its wake-up time, an end node completes it.
        A failing action is recorded on its step and execution (retried with a back-off, failed after MAX_FAILURES)."""
        execution.current_node_id = node_id
        await advance(db, execution)

    async def _execute_action(self, db: AsyncSession, execution: WorkflowExecution, node: dict[str, Any]) -> dict[str, Any]:
        """Runs the node's action (by its name: send_whatsapp, update_inquiry_status, create_task, http_webhook, ...) and returns its
        output, which a step stores. An unknown action is a PermanentError."""
        name = node.get("action") or node.get("action_type")
        handler = workflow_actions.ACTION_HANDLERS.get(str(name))
        if handler is None:
            raise PermanentError(f"unknown action {name!r}")
        ctx = ActionContext(db=db, org_id=execution.organization_id, execution=execution, step=None, data=dict(execution.context))
        output = await handler(ctx, node.get("params", {}))
        if not isinstance(output, dict):
            raise PermanentError(f"action {name!r} must return a dict")
        return output

    async def resume_after_approval(
        self, db: AsyncSession, execution_id: uuid.UUID, approved: bool, decided_by: uuid.UUID | None = None, notes: str | None = None,
        **kwargs: Any,
    ) -> WorkflowExecution:
        """A human decided: continue on the node's approved branch (or its rejected one, which the workflow may route anywhere,
        usually to a message and the end)."""
        return await resume_after_approval(db, execution_id, "approved" if approved else "rejected", decided_by, notes, **kwargs)

    async def resume_after_delay(self, db: AsyncSession, execution_id: uuid.UUID, node_id: str) -> WorkflowExecution | None:
        """Called by the outbox processor when a delay node's time has come."""
        return await resume_after_delay(db, execution_id, node_id)


workflow_engine = WorkflowEngine()
