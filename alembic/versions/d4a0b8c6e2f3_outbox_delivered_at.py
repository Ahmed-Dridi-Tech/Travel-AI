"""outbox_delivered_at

Revision ID: d4a0b8c6e2f3
Revises: c3f9a7e2d5b1
Create Date: 2026-11-27 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4a0b8c6e2f3'
down_revision: Union[str, Sequence[str], None] = 'c3f9a7e2d5b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: when an outbox event was delivered (nullable: events delivered before this change have no time)."""
    op.add_column('outbox_events', sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('outbox_events', 'delivered_at')
