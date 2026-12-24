"""mcp review comments

Phase 2b of docs/mcp-design.md (section 15): comments record where they came
from (source, grant_id) and the scene revision their anchor refers to
(anchor_revision), and MCP calls that change something keep an idempotency
receipt (mcp_receipts). New nullable or defaulted columns and a new table
only, so no batch mode and no change to existing rows beyond the default.

Revision ID: c5d8e2f71a94
Revises: d9f4b6a2c813
Create Date: 2026-12-24

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5d8e2f71a94"
down_revision: str | None = "d9f4b6a2c813"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "comments",
        sa.Column("source", sa.String(length=20), server_default="app", nullable=False),
    )
    op.add_column("comments", sa.Column("grant_id", sa.Uuid(), nullable=True))
    op.add_column("comments", sa.Column("anchor_revision", sa.Integer(), nullable=True))
    op.create_table(
        "mcp_receipts",
        sa.Column("grant_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=100), nullable=False),
        sa.Column("tool", sa.String(length=50), nullable=False),
        sa.Column("payload_hash", sa.String(length=80), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["grant_id"], ["integration_grants.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("grant_id", "idempotency_key", name="uq_mcp_receipts_grant_key"),
    )
    op.create_index("ix_mcp_receipts_grant_id", "mcp_receipts", ["grant_id"])


def downgrade() -> None:
    op.drop_index("ix_mcp_receipts_grant_id", table_name="mcp_receipts")
    op.drop_table("mcp_receipts")
    op.drop_column("comments", "anchor_revision")
    op.drop_column("comments", "grant_id")
    op.drop_column("comments", "source")
