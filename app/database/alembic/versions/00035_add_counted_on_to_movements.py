"""The day a stock count was taken, when entered later

Revision ID: 00035
Revises: 00034
Create Date: 2026-12-03 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "00035"
down_revision: str | None = "00034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("movements", sa.Column("counted_on", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("movements", "counted_on")
