"""Add richtung and fahrzeugtyp columns to kontenregeln.

Revision ID: 0004_rules_direction_vehicle
Revises: 0003_cache_matching_metadata
Create Date: 2026-12-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_rules_direction_vehicle"
down_revision: Union[str, Sequence[str], None] = "0003_cache_matching_metadata"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "kontenregeln",
        sa.Column("richtung", sa.String(length=10), nullable=False, server_default="BEIDE"),
    )
    op.add_column(
        "kontenregeln",
        sa.Column("fahrzeugtyp", sa.String(length=64), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("kontenregeln", "fahrzeugtyp")
    op.drop_column("kontenregeln", "richtung")
