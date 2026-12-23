"""promo offer: a price per promo link that buys PRO + Most Repeated together

promo_referrals.offer_price_birr: the link's offer (NULL = a welcome message only). Existing
links get the default 500.
users.promo_referral_id: the promo link a new user joined through; it makes them eligible.
payment_requests.amount_birr: the price the user was shown when they sent the receipt.

Revision ID: t1p2r3o4m5o6
Revises: s1r2u3n4l5k6
Create Date: 2026-12-23 10:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision: str = "t1p2r3o4m5o6"
down_revision: Union[str, None] = "s1r2u3n4l5k6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("promo_referrals", sa.Column("offer_price_birr", sa.Integer(), nullable=True,
                                               server_default=sa.text("500")))
    op.create_check_constraint("ck_promo_referrals_offer_price_positive", "promo_referrals",
                               "offer_price_birr IS NULL OR offer_price_birr > 0")
    op.add_column("users", sa.Column("promo_referral_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_users_promo_referral_id", "users", "promo_referrals",
                          ["promo_referral_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_users_promo_referral_id", "users", ["promo_referral_id"])
    op.add_column("payment_requests", sa.Column("amount_birr", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("payment_requests", "amount_birr")
    op.drop_index("ix_users_promo_referral_id", table_name="users")
    op.drop_constraint("fk_users_promo_referral_id", "users", type_="foreignkey")
    op.drop_column("users", "promo_referral_id")
    op.drop_constraint("ck_promo_referrals_offer_price_positive", "promo_referrals", type_="check")
    op.drop_column("promo_referrals", "offer_price_birr")
