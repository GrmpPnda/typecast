from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import BaseModel


class Chapter(BaseModel):
    __tablename__ = "chapters"

    work_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("works.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    synopsis: Mapped[str | None] = mapped_column(Text, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    show_title: Mapped[bool] = mapped_column(Boolean, default=True)
    # Set while the author has locked this chapter and every scene in it against changes. Only the
    # owner can set or clear it, from the app (never through MCP).
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    # In the trash when set (app/models/trash.py): hidden from every ORM query.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    trash_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)

    work = relationship("Work", back_populates="chapters")
    scenes = relationship(
        "Scene", back_populates="chapter", lazy="selectin", cascade="all, delete-orphan"
    )
