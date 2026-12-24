"""The trash: deleted works, chapters, scenes, and sections, kept for a while.

Deleting one of these no longer erases it. Its row (and everything inside it:
a chapter's scenes, a work's chapters, scenes, and sections) is stamped with
``deleted_at``, ``deleted_by``, and the ``trash_id`` of one ``TrashItem``, and a
session-level filter (app/models/_trash_events.py) hides stamped rows from
every ORM query. Restoring clears the stamps of that one trash item; anything
trashed separately before it stays in the trash. Items are purged for good
after ``TRASH_DAYS`` (default 30) or when the author empties the trash.

Revisions and comments are untouched while an item is in the trash, so a
restored scene comes back with its history. See docs/scene-history.md, part 4.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import BaseModel

KINDS = ("work", "chapter", "scene", "section")


def trash_days() -> int:
    try:
        return max(1, int(os.environ.get("TYPECAST_TRASH_DAYS", "30")))
    except ValueError:
        return 30


class TrashItem(BaseModel):
    __tablename__ = "trash_items"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    target_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    # The work it belongs to (or is). Purging that work removes this entry too.
    work_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("works.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The chapter a trashed scene came from, for "restore the chapter first".
    parent_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # Counts and labels for the trash list, taken when it was deleted.
    detail: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    purge_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
