"""agent_version_industry_pack

Revision ID: a7d3e1b9c5f6
Revises: f6c2d0a8b4e5
Create Date: 2026-11-28 10:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7d3e1b9c5f6'
down_revision: Union[str, Sequence[str], None] = 'f6c2d0a8b4e5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: the industry pack (a named set of tools, prompt and language) an agent version runs; empty = none."""
    op.add_column('agent_versions', sa.Column('industry_pack', sa.String(length=32), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('agent_versions', 'industry_pack')
