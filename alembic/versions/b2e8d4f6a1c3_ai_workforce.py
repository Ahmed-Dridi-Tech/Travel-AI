"""ai_workforce

Phase 2: agents, agent versions, knowledge bases, documents and chunks, and the default "Rihla" agent of the demo organization.

pgvector is optional. When the extension can be created, knowledge_chunks.embedding is vector(768) with an ivfflat cosine
index; when it cannot (not installed, or the role may not create it), the column is a plain REAL[] and the application
ranks passages in Python (see app/services/vector_store.py). Either way the migration succeeds.

Additive and reversible: no existing table is altered. The downgrade drops the five new tables and leaves the `vector`
extension in place (other objects may use it).

Revision ID: b2e8d4f6a1c3
Revises: a1d7c3e5b9f2
Create Date: 2026-11-28 14:00:00.000000
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b2e8d4f6a1c3'
down_revision: Union[str, Sequence[str], None] = 'a1d7c3e5b9f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Fixed on purpose, like the demo organization's id: seeds, tests and the downgrade can name them.
DEMO_ORG_ID = '00000000-0000-0000-0000-000000000001'
DEMO_AGENT_ID = '00000000-0000-0000-0000-0000000000a1'
DEMO_AGENT_VERSION_ID = '00000000-0000-0000-0000-0000000000b1'
ALL_TOOLS = ['weather', 'hotel_search', 'flight_inquiry', 'exchange_rate', 'faq', 'destination_info', 'create_inquiry']


def _now() -> sa.TextClause:
    return sa.text('now()')


def _jsonb(default: str) -> sa.TextClause:  # the repeated server defaults
    return sa.text(f"'{default}'::jsonb")


def _enable_pgvector() -> bool:
    """True when the vector extension is (now) available. Never raises: a failed attempt is rolled back to a savepoint."""
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first():
        return True
    if not bind.execute(sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")).first():
        return False
    try:
        with bind.begin_nested():
            bind.execute(sa.text('CREATE EXTENSION IF NOT EXISTS vector'))
        return True
    except Exception:  # noqa: BLE001 - permission denied for a non-superuser, or a broken installation
        return False


def upgrade() -> None:
    """Upgrade schema."""
    has_vector = _enable_pgvector()

    op.create_table(
        'agents',
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('industry', sa.String(length=32), server_default=sa.text("'travel'"), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'draft'"), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_agents_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_agents_created_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agents')),
    )
    op.create_index('ix_agents_organization_id_status', 'agents', ['organization_id', 'status'], unique=False)

    op.create_table(
        'agent_versions',
        sa.Column('agent_id', sa.Uuid(), nullable=False),
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('version_number', sa.Integer(), nullable=False),
        sa.Column('instructions', sa.Text(), nullable=False),
        sa.Column('greeting', sa.String(length=500), nullable=True),
        sa.Column('language_config', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('tool_config', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('memory_config', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('knowledge_base_ids', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('[]'), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('published_by', sa.Uuid(), nullable=True),
        sa.Column('evaluation_score', sa.Float(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['agent_id'], ['agents.id'], name=op.f('fk_agent_versions_agent_id_agents'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_agent_versions_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['published_by'], ['users.id'], name=op.f('fk_agent_versions_published_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_agent_versions')),
        sa.UniqueConstraint('agent_id', 'version_number', name=op.f('uq_agent_versions_agent_id')),
    )
    op.create_index(op.f('ix_agent_versions_agent_id'), 'agent_versions', ['agent_id'], unique=False)
    op.create_index(op.f('ix_agent_versions_organization_id'), 'agent_versions', ['organization_id'], unique=False)

    op.create_table(
        'knowledge_bases',
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'active'"), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_knowledge_bases_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_knowledge_bases_created_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_knowledge_bases')),
    )
    op.create_index(op.f('ix_knowledge_bases_organization_id'), 'knowledge_bases', ['organization_id'], unique=False)

    op.create_table(
        'knowledge_documents',
        sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('filename', sa.String(length=255), nullable=False),
        sa.Column('file_type', sa.String(length=20), nullable=False),
        sa.Column('file_size_bytes', sa.BigInteger(), nullable=False),
        sa.Column('status', sa.String(length=16), server_default=sa.text("'pending'"), nullable=False),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('chunk_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('created_by', sa.Uuid(), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_bases.id'], name=op.f('fk_knowledge_documents_knowledge_base_id_knowledge_bases'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_knowledge_documents_organization_id_organizations'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], name=op.f('fk_knowledge_documents_created_by_users'), ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_knowledge_documents')),
    )
    op.create_index(op.f('ix_knowledge_documents_knowledge_base_id'), 'knowledge_documents', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_knowledge_documents_organization_id'), 'knowledge_documents', ['organization_id'], unique=False)

    op.create_table(
        'knowledge_chunks',
        sa.Column('document_id', sa.Uuid(), nullable=False),
        sa.Column('knowledge_base_id', sa.Uuid(), nullable=False),
        sa.Column('organization_id', sa.Uuid(), nullable=False),
        sa.Column('chunk_index', sa.Integer(), nullable=False),
        sa.Column('content', sa.Text(), nullable=False),
        sa.Column('content_tokens', sa.Integer(), nullable=True),
        sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), server_default=_jsonb('{}'), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.ForeignKeyConstraint(['document_id'], ['knowledge_documents.id'], name=op.f('fk_knowledge_chunks_document_id_knowledge_documents'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['knowledge_base_id'], ['knowledge_bases.id'], name=op.f('fk_knowledge_chunks_knowledge_base_id_knowledge_bases'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['organization_id'], ['organizations.id'], name=op.f('fk_knowledge_chunks_organization_id_organizations'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_knowledge_chunks')),
    )
    # the embedding column is added by SQL so its type can depend on pgvector
    op.execute(sa.text('ALTER TABLE knowledge_chunks ADD COLUMN embedding ' + ('vector(768)' if has_vector else 'REAL[]')))
    op.create_index('ix_knowledge_chunks_knowledge_base_id', 'knowledge_chunks', ['knowledge_base_id'], unique=False)
    op.create_index(op.f('ix_knowledge_chunks_document_id'), 'knowledge_chunks', ['document_id'], unique=False)
    op.create_index(op.f('ix_knowledge_chunks_organization_id'), 'knowledge_chunks', ['organization_id'], unique=False)
    if has_vector:
        op.execute(sa.text('CREATE INDEX ix_knowledge_chunks_embedding ON knowledge_chunks USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100)'))

    # The demo organization's agent, mirroring what was hard-coded before agents existed (prompt, greeting, every tool).
    from app.agent.prompts import INDUSTRIES, SYSTEM_PROMPT  # imported here: the snapshot is the text of the day

    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO agents (id, organization_id, name, description, industry, status) "
            "VALUES (CAST(:id AS uuid), CAST(:org AS uuid), 'Rihla', 'The default travel assistant of the demo organization', 'travel', 'active') "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {'id': DEMO_AGENT_ID, 'org': DEMO_ORG_ID},
    )
    bind.execute(
        sa.text(
            "INSERT INTO agent_versions (id, agent_id, organization_id, version_number, instructions, greeting, language_config, "
            "tool_config, memory_config, knowledge_base_ids, published_at) "
            "VALUES (CAST(:id AS uuid), CAST(:agent AS uuid), CAST(:org AS uuid), 1, :instructions, :greeting, CAST(:language AS jsonb), "
            "CAST(:tools AS jsonb), CAST(:memory AS jsonb), '[]'::jsonb, now()) ON CONFLICT (id) DO NOTHING"
        ),
        {
            'id': DEMO_AGENT_VERSION_ID, 'agent': DEMO_AGENT_ID, 'org': DEMO_ORG_ID,
            'instructions': SYSTEM_PROMPT, 'greeting': INDUSTRIES['travel'].greeting,
            'language': json.dumps({'primary': 'fr', 'supported': ['fr', 'en', 'ar', 'tun_ar', 'tun_lat']}),
            'tools': json.dumps({'enabled_tools': ALL_TOOLS}),
            'memory': json.dumps({'turns': 5, 'rescue': True}),
        },
    )


def downgrade() -> None:
    """Downgrade schema: drops the five Phase 2 tables (and the seeded agent with them). The `vector` extension stays."""
    op.drop_index(op.f('ix_knowledge_chunks_organization_id'), table_name='knowledge_chunks')
    op.drop_index(op.f('ix_knowledge_chunks_document_id'), table_name='knowledge_chunks')
    op.drop_index('ix_knowledge_chunks_knowledge_base_id', table_name='knowledge_chunks')
    op.execute(sa.text('DROP INDEX IF EXISTS ix_knowledge_chunks_embedding'))
    op.drop_table('knowledge_chunks')
    op.drop_index(op.f('ix_knowledge_documents_organization_id'), table_name='knowledge_documents')
    op.drop_index(op.f('ix_knowledge_documents_knowledge_base_id'), table_name='knowledge_documents')
    op.drop_table('knowledge_documents')
    op.drop_index(op.f('ix_knowledge_bases_organization_id'), table_name='knowledge_bases')
    op.drop_table('knowledge_bases')
    op.drop_index(op.f('ix_agent_versions_organization_id'), table_name='agent_versions')
    op.drop_index(op.f('ix_agent_versions_agent_id'), table_name='agent_versions')
    op.drop_table('agent_versions')
    op.drop_index('ix_agents_organization_id_status', table_name='agents')
    op.drop_table('agents')
