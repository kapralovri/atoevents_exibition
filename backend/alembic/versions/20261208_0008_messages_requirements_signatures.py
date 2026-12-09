"""messages, stand requirements and final stand signatures

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("event_documents", sa.Column("original_filename", sa.String(length=512), nullable=True))
    op.add_column("event_documents", sa.Column("stand_inventory_id", sa.String(length=64), nullable=True))
    op.create_index(
        "ix_event_documents_stand_inventory_id",
        "event_documents",
        ["stand_inventory_id"],
        unique=False,
    )

    op.add_column("exhibitors", sa.Column("final_stand_signature_s3_key", sa.String(length=512), nullable=True))
    op.add_column("exhibitors", sa.Column("final_stand_signature_name", sa.String(length=256), nullable=True))
    op.add_column("exhibitors", sa.Column("final_stand_signed_by_user_id", sa.Integer(), nullable=True))
    op.add_column("exhibitors", sa.Column("final_stand_signed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("exhibitors", sa.Column("final_stand_signed_pdf_s3_key", sa.String(length=512), nullable=True))
    op.create_foreign_key(
        "fk_exhibitors_final_stand_signed_by_user_id_users",
        "exhibitors",
        "users",
        ["final_stand_signed_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("exhibitor_id", sa.Integer(), nullable=False),
        sa.Column("sender_id", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("attachment_s3_key", sa.String(length=1024), nullable=True),
        sa.Column("attachment_filename", sa.String(length=512), nullable=True),
        sa.Column("attachment_content_type", sa.String(length=128), nullable=True),
        sa.Column("attachment_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["exhibitor_id"], ["exhibitors.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sender_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_messages_exhibitor_id", "messages", ["exhibitor_id"], unique=False)
    op.create_index("ix_messages_created_at", "messages", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_messages_created_at", table_name="messages")
    op.drop_index("ix_messages_exhibitor_id", table_name="messages")
    op.drop_table("messages")
    op.drop_constraint(
        "fk_exhibitors_final_stand_signed_by_user_id_users",
        "exhibitors",
        type_="foreignkey",
    )
    op.drop_column("exhibitors", "final_stand_signed_pdf_s3_key")
    op.drop_column("exhibitors", "final_stand_signed_at")
    op.drop_column("exhibitors", "final_stand_signed_by_user_id")
    op.drop_column("exhibitors", "final_stand_signature_name")
    op.drop_column("exhibitors", "final_stand_signature_s3_key")
    op.drop_index("ix_event_documents_stand_inventory_id", table_name="event_documents")
    op.drop_column("event_documents", "stand_inventory_id")
    op.drop_column("event_documents", "original_filename")
