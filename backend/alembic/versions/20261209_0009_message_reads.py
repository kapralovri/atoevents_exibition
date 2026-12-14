"""per-user read state for exhibitor conversations

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-09

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "message_reads",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("exhibitor_id", sa.Integer(), nullable=False),
        sa.Column("last_read_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["exhibitor_id"], ["exhibitors.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "exhibitor_id", name="uq_message_reads_user_exhibitor"),
    )
    op.create_index("ix_message_reads_user_id", "message_reads", ["user_id"], unique=False)
    op.create_index("ix_message_reads_exhibitor_id", "message_reads", ["exhibitor_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_message_reads_exhibitor_id", table_name="message_reads")
    op.drop_index("ix_message_reads_user_id", table_name="message_reads")
    op.drop_table("message_reads")
