"""revision history and locks

Scene and section revision history (scene_revisions, section_revisions, and a
content_revision counter on each text), locks on scenes, chapters, and works,
and revision retention settings on accounts and works. See
docs/scene-history.md.

Every existing scene and section gets revision 1 holding its current text
(source "baseline"), so history always has a starting point to compare
against.

Columns only, no batch mode: scenes, chapters, works, sections, and users are
all referenced by other tables, and batch mode on SQLite rebuilds a table by
copy-and-drop, which with foreign keys on cascade-deletes the children.

Revision ID: a7c2e9d14b60
Revises: f3a91c7d2e58
Create Date: 2026-12-22

"""
from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "a7c2e9d14b60"
down_revision: str | None = "f3a91c7d2e58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BATCH = 500


def _add_lock_columns(table: str) -> None:
    op.add_column(table, sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True))
    if op.get_bind().dialect.name == "sqlite":
        # Alembic drops an inline ForeignKey from ADD COLUMN on SQLite without a
        # warning, so write it out. CHAR(32) is how sa.Uuid renders there.
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN locked_by CHAR(32) "
            "REFERENCES users (id) ON DELETE SET NULL"
        )
    else:
        op.add_column(
            table,
            sa.Column(
                "locked_by",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )


def _revision_columns(name: str, target: str, target_table: str) -> list:
    return [
        sa.Column(f"{target}_id", sa.Uuid(), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=80), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("restored_from", sa.Integer(), nullable=True),
        sa.Column("pinned", sa.Boolean(), nullable=False),
        sa.Column("edit_session", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.ForeignKeyConstraint([f"{target}_id"], [f"{target_table}.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(f"{target}_id", "revision", name=f"uq_{name}_{target}_revision"),
    ]


def _handle(name: str, target: str) -> sa.Table:
    # A lightweight handle for the baseline inserts, with the column types
    # bulk_insert needs to encode UUIDs for each dialect.
    return sa.table(
        name,
        sa.column("id", sa.Uuid()),
        sa.column(f"{target}_id", sa.Uuid()),
        sa.column("revision", sa.Integer()),
        sa.column("content", sa.Text()),
        sa.column("word_count", sa.Integer()),
        sa.column("content_hash", sa.String()),
        sa.column("source", sa.String()),
        sa.column("pinned", sa.Boolean()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )


def _baseline(handle: sa.Table, target: str, source_table: str) -> None:
    source = sa.table(
        source_table, sa.column("id", sa.Uuid()), sa.column("content", sa.Text())
    )
    rows = op.get_bind().execute(sa.select(source.c.id, source.c.content)).all()
    now = datetime.now(UTC)
    values = []
    for target_id, content in rows:
        content = content or ""
        values.append({
            "id": uuid.uuid4(),
            f"{target}_id": target_id,
            "revision": 1,
            "content": content,
            "word_count": len(content.split()),
            "content_hash": "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "source": "baseline",
            "pinned": False,
            "created_at": now,
            "updated_at": now,
        })
    for start in range(0, len(values), _BATCH):
        op.bulk_insert(handle, values[start:start + _BATCH])


def upgrade() -> None:
    op.add_column(
        "scenes",
        sa.Column("content_revision", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "sections",
        sa.Column("content_revision", sa.Integer(), server_default="1", nullable=False),
    )
    for table in ("scenes", "chapters", "works"):
        _add_lock_columns(table)
    op.add_column("works", sa.Column("revision_retention", sa.Integer(), nullable=True))
    op.add_column("users", sa.Column("revision_retention", sa.Integer(), nullable=True))

    op.create_table("scene_revisions", *_revision_columns("scene_revisions", "scene", "scenes"))
    op.create_index("ix_scene_revisions_scene_id", "scene_revisions", ["scene_id"])
    op.create_table(
        "section_revisions", *_revision_columns("section_revisions", "section", "sections")
    )
    op.create_index("ix_section_revisions_section_id", "section_revisions", ["section_id"])
    _baseline(_handle("scene_revisions", "scene"), "scene", "scenes")
    _baseline(_handle("section_revisions", "section"), "section", "sections")


def downgrade() -> None:
    for name, target in (("section_revisions", "section"), ("scene_revisions", "scene")):
        op.drop_index(f"ix_{name}_{target}_id", table_name=name)
        op.drop_table(name)
    op.drop_column("users", "revision_retention")
    op.drop_column("works", "revision_retention")
    for table in ("works", "chapters", "scenes"):
        op.drop_column(table, "locked_by")
        op.drop_column(table, "locked_at")
    op.drop_column("sections", "content_revision")
    op.drop_column("scenes", "content_revision")
