"""Add the merchant brand name spoken on confirmation calls.

Revision ID: 0003_brand_name
Revises: 0002_next_attempt
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_brand_name"
down_revision: str | None = "0002_next_attempt"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "merchants",
        sa.Column("brand_name", sa.String(length=200), nullable=False, server_default=""),
    )
    # Existing signup brands live in name. Copy them so those calls keep the brand.
    # The shared pilot row stays blank and uses the no-brand greeting.
    op.execute(
        "UPDATE merchants SET brand_name = name WHERE name <> 'Pilot' AND brand_name = ''"
    )


def downgrade() -> None:
    op.drop_column("merchants", "brand_name")
