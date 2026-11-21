"""inquiry_approval_workflow

Human-in-the-loop approval: three new inquiry statuses and the columns that record what the agent
collected and who decided. Autogenerate only detects the columns; the native enum values are added by hand.

Revision ID: 254da7f306a6
Revises: 734a4371c439
Create Date: 2026-11-14 01:48:10.755681

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '254da7f306a6'
down_revision: Union[str, Sequence[str], None] = '734a4371c439'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_STATUSES = ("pending_approval", "approved", "rejected")


def upgrade() -> None:
    """Upgrade schema."""
    # ALTER TYPE ... ADD VALUE cannot be used in the same transaction as the new value, so it commits on its own.
    with op.get_context().autocommit_block():
        for value in NEW_STATUSES:
            op.execute(f"ALTER TYPE inquiry_status ADD VALUE IF NOT EXISTS '{value}'")
    op.add_column('inquiries', sa.Column('agent_summary', sa.Text(), nullable=True))
    op.add_column('inquiries', sa.Column('agent_recommendation', sa.String(length=255), nullable=True))
    op.add_column('inquiries', sa.Column('approved_by', sa.String(length=128), nullable=True))
    op.add_column('inquiries', sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('inquiries', sa.Column('approval_notes', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema. PostgreSQL cannot drop enum values, so the type is rebuilt; inquiries that were
    waiting for or had received a decision go back to 'pending' (the decision details are dropped with the columns)."""
    op.drop_column('inquiries', 'approval_notes')
    op.drop_column('inquiries', 'approved_at')
    op.drop_column('inquiries', 'approved_by')
    op.drop_column('inquiries', 'agent_recommendation')
    op.drop_column('inquiries', 'agent_summary')
    op.execute("UPDATE inquiries SET status = 'pending' WHERE status IN ('pending_approval', 'approved', 'rejected')")
    op.execute("ALTER TABLE inquiries ALTER COLUMN status DROP DEFAULT")
    op.execute("ALTER TYPE inquiry_status RENAME TO inquiry_status_old")
    op.execute("CREATE TYPE inquiry_status AS ENUM ('pending', 'handled', 'closed')")
    op.execute("ALTER TABLE inquiries ALTER COLUMN status TYPE inquiry_status USING status::text::inquiry_status")
    op.execute("ALTER TABLE inquiries ALTER COLUMN status SET DEFAULT 'pending'")
    op.execute("DROP TYPE inquiry_status_old")
