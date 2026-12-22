from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.models.scene import SceneStatus


class SceneCreate(BaseModel):
    title: str | None = None
    sort_order: int = 0
    status: SceneStatus = SceneStatus.OUTLINE
    pov_character: str | None = None
    content: str = ""
    notes: str = ""


class SceneUpdate(BaseModel):
    title: str | None = None
    sort_order: int | None = None
    status: SceneStatus | None = None
    pov_character: str | None = None
    content: str | None = None
    notes: str | None = None
    # The content_revision the editor last loaded. With content, the save is
    # refused (409) if the scene has changed since.
    expected_revision: int | None = None
    # A random ID per open editor, so its autosaves fold into one revision.
    edit_session: str | None = Field(default=None, max_length=64)


class SceneResponse(BaseModel):
    id: uuid.UUID
    chapter_id: uuid.UUID
    title: str | None
    sort_order: int
    word_count: int
    status: SceneStatus
    pov_character: str | None
    content: str
    notes: str
    checkpoint: str | None
    content_revision: int = 1
    locked_at: datetime | None = None
    # "scene", "chapter", or "work" when the scene cannot be changed, else None.
    lock_level: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
