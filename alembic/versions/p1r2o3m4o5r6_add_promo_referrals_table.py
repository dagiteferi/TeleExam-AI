"""add promo_referrals table

Revision ID: p1r2o3m4o5r6
Revises: c3d4e5f6a7b8
Create Date: 2026-11-15 14:30:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = "p1r2o3m4o5r6"
down_revision: Union[str, None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "promo_referrals",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("code", sa.String(32), unique=True, nullable=False),
        sa.Column(
            "welcome_message",
            sa.Text,
            nullable=False,
            server_default=(
                "You'll get a special offer! Start exploring and make your "
                "Exit Exam preparation more effective with TeleExamAI!"
            ),
        ),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("click_count", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_promo_referrals_code", "promo_referrals", ["code"], unique=True)
    op.create_index("ix_promo_referrals_user_id", "promo_referrals", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_promo_referrals_user_id")
    op.drop_index("ix_promo_referrals_code")
    op.drop_table("promo_referrals")
