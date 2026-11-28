"""add payment_request_events table (payment audit trail)

Revision ID: q1p2a3y4e5v6
Revises: p1r2o3m4o5r6
Create Date: 2026-11-28 20:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = "q1p2a3y4e5v6"
down_revision: Union[str, None] = "p1r2o3m4o5r6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payment_request_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "request_id",
            UUID(as_uuid=True),
            sa.ForeignKey("payment_requests.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("kind", sa.String(50), nullable=False, server_default="pro"),
        sa.Column("actor", sa.String(255), nullable=False, server_default="user"),
        sa.Column("detail", sa.Text, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_payment_request_events_request_id", "payment_request_events", ["request_id"])
    op.create_index("ix_payment_request_events_user_id_created", "payment_request_events", ["user_id", "created_at"])
    # Speeds up the "does this user already have a pending payment?" check on every upload
    op.create_index("ix_payment_requests_user_status", "payment_requests", ["user_id", "status"])


def downgrade() -> None:
    op.drop_index("ix_payment_requests_user_status", table_name="payment_requests")
    op.drop_index("ix_payment_request_events_user_id_created", table_name="payment_request_events")
    op.drop_index("ix_payment_request_events_request_id", table_name="payment_request_events")
    op.drop_table("payment_request_events")
