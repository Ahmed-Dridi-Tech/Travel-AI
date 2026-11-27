"""Workflows of an organization: definitions, executions, and the human approvals they wait for. All under
/organizations/{org_id}/workflows: the caller must be an active member of that organization (403 otherwise). Operators and above
read executions and decide approvals; admins and owners create definitions. An id that belongs to another organization is a 404.
"""

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.agents import http_error
from app.core.dependencies import require_role
from app.database.models import Inquiry, Membership, User, WorkflowApproval, WorkflowDefinition, WorkflowExecution, WorkflowStep
from app.database.session import get_db
from app.schemas.workflows import (
    EXECUTION_STATUSES,
    ApprovalOut,
    DecideRequest,
    DefinitionCreate,
    DefinitionOut,
    ExecutionDetail,
    ExecutionOut,
    InquirySummary,
    PendingApprovalOut,
    StepOut,
)
from app.services import audit_service
from app.services import workflow_engine as engine
from app.services.errors import ConflictError, NotFoundError
from app.services.workflow_graph import InvalidGraph, validate_graph

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/organizations/{org_id}/workflows", tags=["workflows"])

operator_up = require_role("operator", "admin", "owner")
admin_up = require_role("admin", "owner")


def _step_out(step: WorkflowStep) -> StepOut:
    out = StepOut.model_validate(step)
    if step.started_at and step.completed_at:
        out.duration_ms = max(int((step.completed_at - step.started_at).total_seconds() * 1000), 0)
    return out


def _inquiry_summary(inquiry: Inquiry | None) -> InquirySummary | None:
    if inquiry is None:
        return None
    return InquirySummary(
        id=inquiry.id, inquiry_type=inquiry.inquiry_type.value, status=inquiry.status.value, destination=inquiry.destination,
        departure_date=inquiry.departure_date, return_date=inquiry.return_date, travelers=inquiry.travelers,
        customer_name=inquiry.customer_name, customer_phone=inquiry.customer_phone, callback_time=inquiry.callback_time,
        agent_summary=inquiry.agent_summary, agent_recommendation=inquiry.agent_recommendation, raw_message=inquiry.raw_message,
        created_at=inquiry.created_at,
    )


# ------------------------------------------------------------------ definitions
@router.post("/definitions", response_model=DefinitionOut, status_code=status.HTTP_201_CREATED)
async def create_definition(
    body: DefinitionCreate, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db),
) -> DefinitionOut:
    """Creates an active workflow. The graph is validated (known node types, every edge pointing at a node, one trigger): a broken
    one is a 422 here, not a failed run later. A new definition with the name of an existing one is its next version."""
    try:
        validate_graph(body.definition)
    except InvalidGraph as exc:
        raise HTTPException(422, f"Invalid workflow: {exc}") from exc
    latest = (
        await db.execute(
            select(func.max(WorkflowDefinition.version)).where(
                WorkflowDefinition.organization_id == member.organization_id, WorkflowDefinition.name == body.name
            )
        )
    ).scalar_one()
    definition = WorkflowDefinition(
        organization_id=member.organization_id, name=body.name, description=body.description, trigger_type=body.trigger_type,
        version=(latest or 0) + 1, definition=body.definition, status="active", created_by=member.user_id,
    )
    db.add(definition)
    await db.flush()
    await audit_service.record(
        db, "workflow.definition.created", organization_id=member.organization_id, user_id=member.user_id,
        resource_type="workflow_definition", resource_id=definition.id, payload={"name": body.name, "trigger": body.trigger_type},
    )
    return DefinitionOut.model_validate(definition)


@router.get("/definitions", response_model=list[DefinitionOut])
async def list_definitions(member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> list[DefinitionOut]:
    rows = (
        await db.execute(
            select(WorkflowDefinition).where(WorkflowDefinition.organization_id == member.organization_id)
            .order_by(WorkflowDefinition.created_at.desc())
        )
    ).scalars().all()
    return [DefinitionOut.model_validate(r) for r in rows]


# ------------------------------------------------------------------ executions
async def _execution_rows(db: AsyncSession, org_id: uuid.UUID, *, execution_id: uuid.UUID | None = None, state: str | None = None,
                          limit: int = 50, offset: int = 0) -> list[tuple[WorkflowExecution, str, int]]:
    steps = select(WorkflowStep.execution_id, func.count().label("n")).group_by(WorkflowStep.execution_id).subquery()
    stmt = (
        select(WorkflowExecution, WorkflowDefinition.name, func.coalesce(steps.c.n, 0))
        .join(WorkflowDefinition, WorkflowDefinition.id == WorkflowExecution.workflow_definition_id)
        .outerjoin(steps, steps.c.execution_id == WorkflowExecution.id)
        .where(WorkflowExecution.organization_id == org_id)
        .order_by(WorkflowExecution.started_at.desc())
    )
    if execution_id is not None:
        stmt = stmt.where(WorkflowExecution.id == execution_id)
    if state is not None:
        stmt = stmt.where(WorkflowExecution.status == state)
    return [(e, name, int(n)) for e, name, n in (await db.execute(stmt.limit(limit).offset(offset))).all()]


def _execution_out(execution: WorkflowExecution, name: str, step_count: int) -> ExecutionOut:
    return ExecutionOut(
        id=execution.id, workflow_definition_id=execution.workflow_definition_id, workflow_name=name, inquiry_id=execution.inquiry_id,
        status=execution.status, current_node_id=execution.current_node_id, step_count=step_count, error_message=execution.error_message,
        attempt_count=execution.attempt_count, started_at=execution.started_at, completed_at=execution.completed_at,
    )


@router.get("/executions", response_model=list[ExecutionOut])
async def list_executions(
    state: str | None = Query(default=None, alias="status", description="running | waiting_human | completed | failed | cancelled"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    member: Membership = Depends(operator_up),
    db: AsyncSession = Depends(get_db),
) -> list[ExecutionOut]:
    if state is not None and state not in EXECUTION_STATUSES:
        raise HTTPException(422, f"status must be one of {', '.join(EXECUTION_STATUSES)}")
    rows = await _execution_rows(db, member.organization_id, state=state, limit=limit, offset=offset)
    return [_execution_out(*row) for row in rows]


@router.get("/executions/{execution_id}", response_model=ExecutionDetail)
async def get_execution(execution_id: uuid.UUID, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ExecutionDetail:
    """The run and everything it did: its steps in order, its approvals, and the pending one (with the inquiry) while it waits."""
    rows = await _execution_rows(db, member.organization_id, execution_id=execution_id)
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workflow execution not found")
    execution, name, step_count = rows[0]
    steps = (await db.execute(select(WorkflowStep).where(WorkflowStep.execution_id == execution.id).order_by(WorkflowStep.created_at))).scalars().all()
    approvals = (
        await db.execute(select(WorkflowApproval).where(WorkflowApproval.execution_id == execution.id).order_by(WorkflowApproval.requested_at))
    ).scalars().all()
    pending = next((a for a in approvals if a.decided_at is None), None)
    pending_out = None
    if pending is not None:
        pending_out = await _pending_out(db, pending, name, next((s.node_id for s in steps if s.id == pending.step_id), ""))
    return ExecutionDetail(
        **_execution_out(execution, name, step_count).model_dump(), trigger_payload=execution.trigger_payload, context=execution.context,
        steps=[_step_out(s) for s in steps], approvals=[ApprovalOut.model_validate(a) for a in approvals], pending_approval=pending_out,
    )


# ------------------------------------------------------------------ approvals
async def _pending_out(db: AsyncSession, approval: WorkflowApproval, workflow_name: str, node_id: str) -> PendingApprovalOut:
    inquiry = await db.get(Inquiry, approval.inquiry_id) if approval.inquiry_id else None
    if inquiry is not None and inquiry.org_id != approval.organization_id:
        inquiry = None
    return PendingApprovalOut(
        **ApprovalOut.model_validate(approval).model_dump(), workflow_name=workflow_name, node_id=node_id, inquiry=_inquiry_summary(inquiry),
    )


@router.get("/approvals/pending", response_model=list[PendingApprovalOut])
async def pending_approvals(member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> list[PendingApprovalOut]:
    """The approvals waiting for a person, oldest first, each with its inquiry."""
    rows = (
        await db.execute(
            select(WorkflowApproval, WorkflowDefinition.name, WorkflowStep.node_id)
            .join(WorkflowExecution, WorkflowExecution.id == WorkflowApproval.execution_id)
            .join(WorkflowDefinition, WorkflowDefinition.id == WorkflowExecution.workflow_definition_id)
            .join(WorkflowStep, WorkflowStep.id == WorkflowApproval.step_id)
            .where(WorkflowApproval.organization_id == member.organization_id, WorkflowApproval.decided_at.is_(None),
                   WorkflowExecution.status == "waiting_human")
            .order_by(WorkflowApproval.requested_at)
        )
    ).all()
    return [await _pending_out(db, approval, name, node_id) for approval, name, node_id in rows]


@router.post("/approvals/{approval_id}/decide", response_model=ApprovalOut)
async def decide_approval(
    approval_id: uuid.UUID, body: DecideRequest, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db),
) -> ApprovalOut:
    """A person approves or rejects. The decision is recorded, the inquiry follows it, and the workflow carries on along the matching
    branch (telling the customer, for example) before this returns. An approval that was already decided is a 409."""
    approval = (
        await db.execute(
            select(WorkflowApproval).where(WorkflowApproval.id == approval_id, WorkflowApproval.organization_id == member.organization_id)
        )
    ).scalar_one_or_none()
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Approval not found")  # another organization's approval looks like no approval
    if approval.decided_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This approval was already decided")
    user = await db.get(User, member.user_id)
    try:
        await engine.workflow_engine.resume_after_approval(
            db, approval.execution_id, body.decision == "approved", member.user_id, body.notes, org_id=member.organization_id,
            decided_by_name=(user.full_name or user.email) if user else None,
        )
    except (NotFoundError, ConflictError) as exc:
        raise http_error(exc) from exc
    await db.refresh(approval)
    await audit_service.record(
        db, f"workflow.approval.{body.decision}", organization_id=member.organization_id, user_id=member.user_id,
        resource_type="workflow_approval", resource_id=approval.id, payload={"execution_id": str(approval.execution_id)},
    )
    if body.decision == "approved" and approval.inquiry_id is not None:
        await _start_approved_workflow(db, member.organization_id, approval.inquiry_id)
    return ApprovalOut.model_validate(approval)


async def _start_approved_workflow(db: AsyncSession, org_id: uuid.UUID, inquiry_id: uuid.UUID) -> None:
    """An approved inquiry starts the organization's `inquiry_approved` workflow, if it has one. Never breaks the decision."""
    try:
        inquiry = await db.get(Inquiry, inquiry_id)
        if inquiry is None or inquiry.org_id != org_id:
            return
        payload = {"inquiry_id": str(inquiry.id), "customer_phone": inquiry.customer_phone, "intent": f"{inquiry.inquiry_type.value}_inquiry"}
        async with db.begin_nested():
            await engine.workflow_engine.trigger_workflow(db, org_id, "inquiry_approved", payload, f"inquiry_approved:{inquiry.id}", inquiry.id)
        await db.commit()
        engine.start_pending_runs(db)
    except Exception:  # noqa: BLE001
        logger.exception("Could not start the inquiry_approved workflow")
