from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import BaseModel


class Comment(BaseModel):
    __tablename__ = "comments"

    scene_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scenes.id", ondelete="CASCADE"), nullable=False
    )
    anchor_text: Mapped[str] = mapped_column(Text, default="")
    anchor_from: Mapped[int] = mapped_column(Integer, default=0)
    anchor_to: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text, default="")
    suggestion: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    author: Mapped[str] = mapped_column(String(200), default="user")
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    # Where the comment came from: "app" (the author or the built-in AI) or
    # "mcp" (an AI integration; design 15.4). MCP comments anchor strictly: Apply
    # uses the exact anchor and refuses rather than guessing.
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="app", server_default="app"
    )
    # The integration grant that wrote it. Not a foreign key: grants are local
    # credentials, never exported, while comments travel with backups.
    grant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # The scene's content_revision the anchor offsets refer to (MCP comments).
    anchor_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)

    scene = relationship("Scene", back_populates="comments")
