"""Add supplier_vat and artikelcode metadata columns to cache_konten.

Revision ID: 0003_cache_matching_metadata
Revises: 0002_invoices_and_bpoint_iva
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_cache_matching_metadata"
down_revision: Union[str, Sequence[str], None] = "0002_invoices_and_bpoint_iva"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "cache_konten",
        sa.Column("supplier_vat", sa.String(length=50), nullable=False, server_default=""),
    )
    op.add_column(
        "cache_konten",
        sa.Column("artikelcode", sa.String(length=120), nullable=False, server_default=""),
    )
    op.create_index(
        "idx_cache_kunde_vat_art",
        "cache_konten",
        ["kunde_id", "supplier_vat", "artikelcode"],
    )


def downgrade() -> None:
    op.drop_index("idx_cache_kunde_vat_art", table_name="cache_konten")
    op.drop_column("cache_konten", "artikelcode")
    op.drop_column("cache_konten", "supplier_vat")
