"""trash

Deleting a work, chapter, scene, or section moves it to the trash instead of
erasing it (docs/scene-history.md, part 4): deleted_at, deleted_by, and
trash_id on the four tables, and trash_items listing what is in the trash.
Nullable columns and a new table only, so no batch mode and no change to
existing rows: nothing is in the trash after the upgrade.

MERGE NOTE: branch mcp-review adds c5d8e2f71a94, also on a7c2e9d14b60.
Whichever branch merges second must set its down_revision to the other's
revision, or startup migration fails on two heads.

Revision ID: d9f4b6a2c813
Revises: a7c2e9d14b60
Create Date: 2026-12-24

"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9f4b6a2c813"
down_revision: str | None = "a7c2e9d14b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("works", "chapters", "scenes", "sections")


def upgrade() -> None:
    sqlite = op.get_bind().dialect.name == "sqlite"
    for table in TABLES:
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        if sqlite:
            # Alembic drops an inline ForeignKey from ADD COLUMN on SQLite
            # without a warning, so write it out. CHAR(32) is sa.Uuid there.
            op.execute(
                f"ALTER TABLE {table} ADD COLUMN deleted_by CHAR(32) "
                "REFERENCES users (id) ON DELETE SET NULL"
            )
        else:
            op.add_column(
                table,
                sa.Column(
                    "deleted_by",
                    sa.Uuid(),
                    sa.ForeignKey("users.id", ondelete="SET NULL"),
                    nullable=True,
                ),
            )
        op.add_column(table, sa.Column("trash_id", sa.Uuid(), nullable=True))
        op.create_index(f"ix_{table}_trash_id", table, ["trash_id"])
    op.create_table(
        "trash_items",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("work_id", sa.Uuid(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purge_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_trash_items_user_id", "trash_items", ["user_id"])
    op.create_index("ix_trash_items_work_id", "trash_items", ["work_id"])


def downgrade() -> None:
    op.drop_index("ix_trash_items_work_id", table_name="trash_items")
    op.drop_index("ix_trash_items_user_id", table_name="trash_items")
    op.drop_table("trash_items")
    for table in reversed(TABLES):
        op.drop_index(f"ix_{table}_trash_id", table_name=table)
        op.drop_column(table, "trash_id")
        op.drop_column(table, "deleted_by")
        op.drop_column(table, "deleted_at")
