"""add users.most_repeated_unlocked (Most Repeated add-on)

The paid add-on that opens every Most Repeated topic. Like secondary_department_unlocked it only
counts while the student is PRO (see UserAccess / most_repeated_service.access_for).

Revision ID: s1r2u3n4l5k6
Revises: r1e2p3e4a5t6
Create Date: 2026-12-05 14:00:00.000000+00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "s1r2u3n4l5k6"
down_revision: Union[str, None] = "r1e2p3e4a5t6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("most_repeated_unlocked", sa.Boolean(), nullable=False,
                                     server_default=sa.text("false")))


def downgrade() -> None:
    op.drop_column("users", "most_repeated_unlocked")
