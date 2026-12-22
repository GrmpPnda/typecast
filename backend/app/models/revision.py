"""Saved versions of scene and section text.

Every committed change to a scene's or section's Markdown is stored as a full
snapshot, numbered by a per-text counter that only goes up (the target's
``content_revision``). Rows are written only by app/services/revisions.py,
which also prunes them to the owner's retention limit. Restoring a revision
writes a new one; nothing here is ever renumbered except an editor autosave
folded into the latest editor revision (see revisions.save_content).
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import BaseModel

# How a revision came about. Stored as a string so a new source needs no
# enum migration.
SOURCES = (
    "baseline",       # the text a scene had when history began
    "created",        # the text a new scene or section was created with
    "editor",         # the author typing in Typecast
    "ai_chat",        # Typecast's built-in AI assistant
    "comment_apply",  # a comment's suggestion applied
    "comment_revert", # reverted to the checkpoint before AI changes
    "comment_rewrite",# rewritten by AI from the open comments
    "restore",        # an earlier revision restored
    "split",          # the first half of a scene split in two
    "import",         # created by an import
)


class _RevisionColumns:
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    restored_from: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The open editor that made an "editor" revision (a random ID per editor
    # session). Later autosaves fold into this revision only from the same
    # editor, never from another tab or device of the same account.
    edit_session: Mapped[str | None] = mapped_column(String(64), nullable=True)


class SceneRevision(_RevisionColumns, BaseModel):
    __tablename__ = "scene_revisions"
    __table_args__ = (
        UniqueConstraint("scene_id", "revision", name="uq_scene_revisions_scene_revision"),
    )

    scene_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scenes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class SectionRevision(_RevisionColumns, BaseModel):
    __tablename__ = "section_revisions"
    __table_args__ = (
        UniqueConstraint("section_id", "revision", name="uq_section_revisions_section_revision"),
    )

    section_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
