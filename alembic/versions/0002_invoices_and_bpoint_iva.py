"""Add processed_invoices and bpoint_iva_mappings tables.

Revision ID: 0002_invoices_and_bpoint_iva
Revises: 0001_initial_schema
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_invoices_and_bpoint_iva"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "processed_invoices",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("kunde_id", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("supplier_vat", sa.String(length=50), nullable=False, server_default=""),
        sa.Column("invoice_number", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("invoice_date", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("doc_type", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("total_amount", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("filename", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("processed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["kunde_id"], ["kunden.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kunde_id", "sha256", name="uq_processed_invoice_hash"),
    )
    op.create_index("ix_processed_invoices_kunde_id", "processed_invoices", ["kunde_id"])
    op.create_index(
        "idx_processed_inv_meta",
        "processed_invoices",
        ["kunde_id", "supplier_vat", "invoice_number", "invoice_date"],
    )

    op.create_table(
        "bpoint_iva_mappings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("mwst_rate", sa.String(length=16), nullable=False),
        sa.Column("natura_code", sa.String(length=20), nullable=False, server_default=""),
        sa.Column("bpoint_code", sa.String(length=20), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mwst_rate", "natura_code", name="uq_bpoint_iva_rate_natura"),
    )


def downgrade() -> None:
    op.drop_table("bpoint_iva_mappings")
    op.drop_index("idx_processed_inv_meta", table_name="processed_invoices")
    op.drop_index("ix_processed_invoices_kunde_id", table_name="processed_invoices")
    op.drop_table("processed_invoices")
