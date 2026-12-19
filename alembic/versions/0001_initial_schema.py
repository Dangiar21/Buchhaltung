"""Initial unified database schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "kunden",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("folder_name", sa.String(length=255), nullable=False),
        sa.Column("rechtsform", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("beschreibung", sa.Text(), nullable=False, server_default=""),
        sa.Column("partita_iva", sa.String(length=50), nullable=False, server_default=""),
        sa.Column("codice_fiscale", sa.String(length=50), nullable=False, server_default=""),
        sa.Column("regime_contabile", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("liquidazione_iva", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("adresse", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("pec", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("sdi", sa.String(length=50), nullable=False, server_default=""),
        sa.Column("iban", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("folder_name"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "fahrzeuge",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("kennzeichen", sa.String(length=32), nullable=False),
        sa.Column("fahrzeugtyp", sa.String(length=64), nullable=False, server_default="UNBEKANNT"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kennzeichen"),
    )

    op.create_table(
        "cache_konten",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("kunde_id", sa.Integer(), nullable=False),
        sa.Column("supplier", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("context", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("konto_code", sa.String(length=120), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="ki"),
        sa.Column("model_name", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("confidence", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["kunde_id"], ["kunden.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kunde_id", "supplier", "description", "context", name="uq_cache_konten_key"),
    )
    op.create_index("ix_cache_konten_kunde_id", "cache_konten", ["kunde_id"])
    op.create_index("idx_cache_kunde_supplier", "cache_konten", ["kunde_id", "supplier"])

    op.create_table(
        "kontenregeln",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("kunde_id", sa.Integer(), nullable=True),
        sa.Column("lieferant", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("suchbegriff", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("natura_code", sa.String(length=20), nullable=False, server_default=""),
        sa.Column("konto_code", sa.String(length=120), nullable=False),
        sa.Column("prioritaet", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["kunde_id"], ["kunden.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_kontenregeln_kunde_id", "kontenregeln", ["kunde_id"])
    op.create_index("idx_regeln_kunde_prio", "kontenregeln", ["kunde_id", "prioritaet"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("timestamp", sa.DateTime(), nullable=False),
        sa.Column("kunde_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("details", sa.Text(), nullable=False, server_default=""),
        sa.ForeignKeyConstraint(["kunde_id"], ["kunden.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_audit_logs_timestamp", "audit_logs", ["timestamp"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_timestamp", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_index("idx_regeln_kunde_prio", table_name="kontenregeln")
    op.drop_index("ix_kontenregeln_kunde_id", table_name="kontenregeln")
    op.drop_table("kontenregeln")
    op.drop_index("idx_cache_kunde_supplier", table_name="cache_konten")
    op.drop_index("ix_cache_konten_kunde_id", table_name="cache_konten")
    op.drop_table("cache_konten")
    op.drop_table("fahrzeuge")
    op.drop_table("kunden")
