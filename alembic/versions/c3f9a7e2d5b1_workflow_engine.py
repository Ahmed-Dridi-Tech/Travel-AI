"""workflow_engine

Phase 3: workflow definitions, executions, steps, approvals and the outbox; inquiries.workflow_execution_id; the demo
organization's active "Inquiry Approval" workflow.

Additive and reversible. inquiries gains one nullable column (workflow_execution_id): every existing row keeps working with no
workflow, exactly as before. The two foreign keys between inquiries and workflow_executions point at each other, so the
inquiries -> workflow_executions one is added after both tables exist.

Revision ID: c3f9a7e2d5b1
Revises: b2e8d4f6a1c3
Create Date: 2026-11-29 09:00:00.000000
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c3f9a7e2d5b1'
down_revision: Union[str, Sequence[str], None] = 'b2e8d4f6a1c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEMO_ORG_ID = '00000000-0000-0000-0000-000000000001'
DEMO_WORKFLOW_ID = '00000000-0000-0000-0000-0000000000c1'


def _now() -> sa.TextClause:
    return sa.text('now()')


def _jsonb(default: str) -> sa.TextClause:
    return sa.text(f"'{default}'::jsonb")


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'workflow_definitions',
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('trigger_type', sa.String(length=32), nullable=False),
        sa.Column('version', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('definition', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'draft'"), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_workflow_definitions_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_workflow_definitions_created_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_definitions')),
    )
    op.create_index('ix_workflow_definitions_organization_id_trigger_type_status', 'workflow_definitions', ['organization_id', 'trigger_type', 'status'], unique=False)

    op.create_table(
        'workflow_executions',
        sa.Column('workflow_definition_id', sa.Uuid(), nullable=False),
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('inquiry_id', sa.Uuid(), nullable=True),
        sa.Column('trigger_payload', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'running'"), nullable=False),
        sa.Column('current_node_id', sa.String(length=64), nullable=True),
        sa.Column('context', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('attempt_count', sa.Integer(), server_default=sa.text('1'), nullable=False),
        sa.Column('idempotency_key', sa.String(length=255), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_retry_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['workflow_definition_id'], ['workflow_definitions.id'], name=op.f('fk_workflow_executions_workflow_definition_id_workflow_definitions'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_workflow_executions_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['inquiry_id'], ['inquiries.id'], name=op.f('fk_workflow_executions_inquiry_id_inquiries'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_executions')),
    )
    op.create_index(op.f('ix_workflow_executions_workflow_definition_id'), 'workflow_executions', ['workflow_definition_id'], unique=False)
    op.create_index(op.f('ix_workflow_executions_inquiry_id'), 'workflow_executions', ['inquiry_id'], unique=False)
    op.create_index('ix_workflow_executions_organization_id_status', 'workflow_executions', ['organization_id', 'status'], unique=False)
    op.create_index(
        'uq_workflow_executions_idempotency_key', 'workflow_executions', ['idempotency_key'], unique=True,
        postgresql_where=sa.text('idempotency_key IS NOT NULL'),
    )

    op.create_table(
        'workflow_steps',
        sa.Column('execution_id', sa.Uuid(), nullable=False),
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('node_id', sa.String(length=64), nullable=False),
        sa.Column('node_type', sa.String(length=24), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('input_data', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('output_data', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('attempt_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['execution_id'], ['workflow_executions.id'], name=op.f('fk_workflow_steps_execution_id_workflow_executions'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_workflow_steps_organization_id_organizations'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_steps')),
    )
    op.create_index(op.f('ix_workflow_steps_execution_id'), 'workflow_steps', ['execution_id'], unique=False)

    op.create_table(
        'workflow_approvals',
        sa.Column('execution_id', sa.Uuid(), nullable=False),
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('step_id', sa.Uuid(), nullable=False),
        sa.Column('inquiry_id', sa.Uuid(), nullable=True),
        sa.Column('requested_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('decision', sa.String(length=16), nullable=True),
        sa.Column('decided_by', sa.Uuid(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('timeout_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(['execution_id'], ['workflow_executions.id'], name=op.f('fk_workflow_approvals_execution_id_workflow_executions'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_workflow_approvals_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['step_id'], ['workflow_steps.id'], name=op.f('fk_workflow_approvals_step_id_workflow_steps'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['inquiry_id'], ['inquiries.id'], name=op.f('fk_workflow_approvals_inquiry_id_inquiries'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['decided_by'], ['users.id'], name=op.f('fk_workflow_approvals_decided_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_workflow_approvals')),
    )
    op.create_index(op.f('ix_workflow_approvals_execution_id'), 'workflow_approvals', ['execution_id'], unique=False)
    op.create_index(op.f('ix_workflow_approvals_step_id'), 'workflow_approvals', ['step_id'], unique=False)

    op.create_table(
        'outbox_events',
        sa.Column('organization_id', sa.Uuid(), nullable=True),
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('attempt_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('process_after', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_outbox_events_organization_id_organizations'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_outbox_events')),
    )
    op.create_index('ix_outbox_events_status_process_after', 'outbox_events', ['status', 'process_after'], unique=False, postgresql_where=sa.text("status = 'pending'"))

    # inquiries -> its workflow execution (added last: the two tables point at each other)
    op.add_column('inquiries', sa.Column('workflow_execution_id', sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f('fk_inquiries_workflow_execution_id_workflow_executions'), 'inquiries', 'workflow_executions', ['workflow_execution_id'], ['id'], ondelete='SET NULL',
    )
    op.create_index(op.f('ix_inquiries_workflow_execution_id'), 'inquiries', ['workflow_execution_id'], unique=False)

    # The demo organization's approval workflow (the snapshot of the graph of the day)
    from app.services.workflow_graph import INQUIRY_APPROVAL_GRAPH

    op.get_bind().execute(
        sa.text(
            "INSERT INTO workflow_definitions (id, organization_id, name, description, trigger_type, version, definition, status) "
            "VALUES (CAST(:id AS uuid), CAST(:org AS uuid), 'Inquiry Approval', "
            "'Records a flight or hotel request, tells the agency, waits for a human decision, then tells the customer', "
            "'inquiry_created', 1, CAST(:graph AS jsonb), 'active') ON CONFLICT (id) DO NOTHING"
        ),
        {'id': DEMO_WORKFLOW_ID, 'org': DEMO_ORG_ID, 'graph': json.dumps(INQUIRY_APPROVAL_GRAPH)},
    )


def downgrade() -> None:
    """Downgrade schema: removes inquiries.workflow_execution_id and the six Phase 3 tables. Inquiries themselves are untouched."""
    op.drop_index(op.f('ix_inquiries_workflow_execution_id'), table_name='inquiries')
    op.drop_constraint(op.f('fk_inquiries_workflow_execution_id_workflow_executions'), 'inquiries', type_='foreignkey')
    op.drop_column('inquiries', 'workflow_execution_id')
    op.drop_index('ix_outbox_events_status_process_after', table_name='outbox_events', postgresql_where=sa.text("status = 'pending'"))
    op.drop_table('outbox_events')
    op.drop_index(op.f('ix_workflow_approvals_step_id'), table_name='workflow_approvals')
    op.drop_index(op.f('ix_workflow_approvals_execution_id'), table_name='workflow_approvals')
    op.drop_table('workflow_approvals')
    op.drop_index(op.f('ix_workflow_steps_execution_id'), table_name='workflow_steps')
    op.drop_table('workflow_steps')
    op.drop_index('uq_workflow_executions_idempotency_key', table_name='workflow_executions', postgresql_where=sa.text('idempotency_key IS NOT NULL'))
    op.drop_index('ix_workflow_executions_organization_id_status', table_name='workflow_executions')
    op.drop_index(op.f('ix_workflow_executions_inquiry_id'), table_name='workflow_executions')
    op.drop_index(op.f('ix_workflow_executions_workflow_definition_id'), table_name='workflow_executions')
    op.drop_table('workflow_executions')
    op.drop_index('ix_workflow_definitions_organization_id_trigger_type_status', table_name='workflow_definitions')
    op.drop_table('workflow_definitions')
