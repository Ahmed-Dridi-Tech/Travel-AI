"""inquiry_type_appointment

Revision ID: b8e4f2c0d6a7
Revises: a7d3e1b9c5f6
Create Date: 2026-11-28 10:10:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'b8e4f2c0d6a7'
down_revision: Union[str, Sequence[str], None] = 'a7d3e1b9c5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: a medical appointment request is an inquiry of its own kind (healthcare pack)."""
    # ALTER TYPE ... ADD VALUE cannot be used in the same transaction as the new value, so it commits on its own.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE inquiry_type ADD VALUE IF NOT EXISTS 'appointment'")


def downgrade() -> None:
    """Downgrade schema. PostgreSQL cannot drop enum values, so the type is rebuilt; appointment requests become 'other'."""
    op.execute("UPDATE inquiries SET inquiry_type = 'other' WHERE inquiry_type = 'appointment'")
    op.execute("ALTER TYPE inquiry_type RENAME TO inquiry_type_old")
    op.execute("CREATE TYPE inquiry_type AS ENUM ('flight', 'hotel', 'package', 'other')")
    op.execute("ALTER TABLE inquiries ALTER COLUMN inquiry_type TYPE inquiry_type USING inquiry_type::text::inquiry_type")
    op.execute("DROP TYPE inquiry_type_old")
