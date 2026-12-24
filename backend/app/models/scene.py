from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import BaseModel


class SceneStatus(enum.StrEnum):
    OUTLINE = "outline"
    DRAFT = "draft"
    REVISION = "revision"
    FINAL = "final"


class Scene(BaseModel):
    __tablename__ = "scenes"

    chapter_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chapters.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[SceneStatus] = mapped_column(Enum(SceneStatus), default=SceneStatus.OUTLINE)
    pov_character: Mapped[str | None] = mapped_column(String(200), nullable=True)

    notes: Mapped[str] = mapped_column(Text, default="")
    checkpoint: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # The number of the latest revision of `content`; goes up on every change.
    # Change content only through app/services/revisions.py.
    content_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    # Set while the author has locked this scene against changes. Only the
    # owner can set or clear it, from the app (never through MCP).
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    chapter = relationship("Chapter", back_populates="scenes")
    comments = relationship("Comment", back_populates="scene", cascade="all, delete-orphan")
    # In the trash when set (app/models/trash.py): hidden from every ORM query.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    trash_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)

    revisions = relationship(
        "SceneRevision", cascade="all, delete-orphan", passive_deletes=True, lazy="raise"
    )
