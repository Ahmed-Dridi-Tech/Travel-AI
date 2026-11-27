"""multi_tenancy_auth

Phase 1: organizations, users, memberships, api_keys, audit_logs, and org_id on the tenant-owned tables.

Additive and reversible. Existing rows are backfilled into the fixed "Demo Agency" organization, then org_id becomes
NOT NULL. Nothing is dropped on the way up; the downgrade removes only what this revision added.

Revision ID: a1d7c3e5b9f2
Revises: 8c1f5a2d9b47
Create Date: 2026-11-28 10:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a1d7c3e5b9f2'
down_revision: Union[str, Sequence[str], None] = '8c1f5a2d9b47'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Fixed on purpose (app.core.constants.DEMO_ORG_ID): a migration must not change when application code does.
DEMO_ORG_ID = '00000000-0000-0000-0000-000000000001'
TENANT_TABLES = ('conversations', 'inquiries', 'destinations', 'feedback')


def _now() -> sa.TextClause:
    return sa.text('now()')


def upgrade() -> None:
    """Upgrade schema."""
    # 1-5: the new tables
    op.create_table(
        'organizations',
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('slug', sa.String(length=50), nullable=False),
        sa.Column('industry', sa.String(length=32), server_default=sa.text("'travel'"), nullable=False),
        sa.Column('plan', sa.String(length=32), server_default=sa.text("'starter'"), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'active'"), nullable=False),
        sa.Column('settings', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_organizations')),
    )
    op.create_index(op.f('ix_organizations_slug'), 'organizations', ['slug'], unique=True)

    op.create_table(
        'users',
        sa.Column('email', sa.String(length=254), nullable=False),
        sa.Column('hashed_password', sa.String(length=255), nullable=False),
        sa.Column('full_name', sa.String(length=100), nullable=True),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('is_verified', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_users')),
    )
    op.create_index(op.f('ix_users_email'), 'users', ['email'], unique=True)

    op.create_table(
        'memberships',
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_memberships_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_memberships_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_memberships')),
        sa.UniqueConstraint('organization_id', 'user_id', name=op.f('uq_memberships_organization_id')),
    )
    op.create_index(op.f('ix_memberships_organization_id'), 'memberships', ['organization_id'], unique=False)
    op.create_index(op.f('ix_memberships_user_id'), 'memberships', ['user_id'], unique=False)

    op.create_table(
        'api_keys',
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('key_prefix', sa.String(length=8), nullable=False),
        sa.Column('key_hash', sa.String(length=255), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_api_keys_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_api_keys_created_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_api_keys')),
        sa.UniqueConstraint('key_hash', name=op.f('uq_api_keys_key_hash')),
    )
    op.create_index(op.f('ix_api_keys_organization_id'), 'api_keys', ['organization_id'], unique=False)
    op.create_index(op.f('ix_api_keys_key_prefix'), 'api_keys', ['key_prefix'], unique=False)

    op.create_table(
        'audit_logs',
        sa.Column('organization_id', sa.Uuid(), nullable=True),
        sa.Column('user_id', sa.Uuid(), nullable=True),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('resource_type', sa.String(length=32), nullable=True),
        sa.Column('resource_id', sa.String(length=64), nullable=True),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('ip_address', sa.String(length=64), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_audit_logs_organization_id_organizations'), ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_audit_logs_user_id_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_logs')),
    )
    op.create_index('ix_audit_logs_organization_id_created_at', 'audit_logs', ['organization_id', 'created_at'], unique=False)
    op.create_index('ix_audit_logs_action_created_at', 'audit_logs', ['action', 'created_at'], unique=False)

    # 6: the default organization (fixed id, so seeds and the unauthenticated demo can name it)
    op.execute(
        sa.text(
            "INSERT INTO organizations (id, name, slug, industry, plan, status, settings) "
            "VALUES (CAST(:id AS uuid), 'Demo Agency', 'demo-agency', 'travel', 'starter', 'active', '{}'::jsonb) "
            "ON CONFLICT (id) DO NOTHING"
        ).bindparams(id=DEMO_ORG_ID)
    )

    # 7: org_id, nullable first (batch_alter_table also keeps this revision portable to engines that cannot ALTER in place)
    for table in TENANT_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column('org_id', sa.Uuid(), nullable=True))
            batch.create_foreign_key(op.f(f'fk_{table}_org_id_organizations'), 'organizations', ['org_id'], ['id'])

    # 8: backfill every existing row into the demo organization
    for table in TENANT_TABLES:
        op.execute(sa.text(f'UPDATE {table} SET org_id = CAST(:org AS uuid) WHERE org_id IS NULL').bindparams(org=DEMO_ORG_ID))

    # 9 + 10: NOT NULL and an index per table
    for table in TENANT_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.alter_column('org_id', existing_type=sa.Uuid(), nullable=False)
            batch.create_index(op.f(f'ix_{table}_org_id'), ['org_id'], unique=False)

    # A slug identifies a destination inside one organization, not across all of them: otherwise a second organization
    # could never hold its own "djerba". (The shared catalogue stays visible to everybody; see the destination repository.)
    op.drop_index(op.f('ix_destinations_slug'), table_name='destinations')
    op.create_index(op.f('ix_destinations_slug'), 'destinations', ['slug'], unique=False)
    op.create_unique_constraint(op.f('uq_destinations_org_id'), 'destinations', ['org_id', 'slug'])


def downgrade() -> None:
    """Downgrade schema: removes org_id and the new tables, nothing else. The organizations' data is lost with them.
    (Restoring the global unique slug fails if two organizations have meanwhile created the same slug: remove those first.)"""
    op.drop_constraint(op.f('uq_destinations_org_id'), 'destinations', type_='unique')
    op.drop_index(op.f('ix_destinations_slug'), table_name='destinations')
    op.create_index(op.f('ix_destinations_slug'), 'destinations', ['slug'], unique=True)

    for table in reversed(TENANT_TABLES):
        with op.batch_alter_table(table) as batch:
            batch.drop_index(op.f(f'ix_{table}_org_id'))
            batch.drop_constraint(op.f(f'fk_{table}_org_id_organizations'), type_='foreignkey')
            batch.drop_column('org_id')

    op.drop_index('ix_audit_logs_action_created_at', table_name='audit_logs')
    op.drop_index('ix_audit_logs_organization_id_created_at', table_name='audit_logs')
    op.drop_table('audit_logs')
    op.drop_index(op.f('ix_api_keys_key_prefix'), table_name='api_keys')
    op.drop_index(op.f('ix_api_keys_organization_id'), table_name='api_keys')
    op.drop_table('api_keys')
    op.drop_index(op.f('ix_memberships_user_id'), table_name='memberships')
    op.drop_index(op.f('ix_memberships_organization_id'), table_name='memberships')
    op.drop_table('memberships')
    op.drop_index(op.f('ix_users_email'), table_name='users')
    op.drop_table('users')
    op.drop_index(op.f('ix_organizations_slug'), table_name='organizations')
    op.drop_table('organizations')
