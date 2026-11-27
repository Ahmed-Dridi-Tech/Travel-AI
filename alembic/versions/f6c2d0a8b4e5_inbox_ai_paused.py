"""inbox_ai_paused

Revision ID: f6c2d0a8b4e5
Revises: e5b1c9d7f3a4
Create Date: 2026-11-28 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f6c2d0a8b4e5'
down_revision: Union[str, Sequence[str], None] = 'e5b1c9d7f3a4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: a human has taken the conversation, so the AI assistant stays quiet in it."""
    op.add_column('inbox_conversations', sa.Column('ai_paused', sa.Boolean(), server_default=sa.text('false'), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('inbox_conversations', 'ai_paused')
