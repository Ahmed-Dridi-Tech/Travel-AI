"""inquiry_contact_details

Revision ID: 8c1f5a2d9b47
Revises: 30add03c8b0e
Create Date: 2026-11-23 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8c1f5a2d9b47'
down_revision: Union[str, Sequence[str], None] = '30add03c8b0e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: who to call back, and when (both nullable: inquiries recorded before this change have neither)."""
    op.add_column('inquiries', sa.Column('customer_name', sa.String(length=128), nullable=True))
    op.add_column('inquiries', sa.Column('callback_time', sa.String(length=128), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('inquiries', 'callback_time')
    op.drop_column('inquiries', 'customer_name')
