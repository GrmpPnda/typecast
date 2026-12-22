from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field


class RevisionSummary(BaseModel):
    revision: int
    word_count: int
    content_hash: str
    source: str
    reason: str | None
    restored_from: int | None
    pinned: bool
    actor_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    is_current: bool = False


class RevisionList(BaseModel):
    current_revision: int
    retention: int  # revisions kept; 0 = unlimited
    total: int
    items: list[RevisionSummary]
    next_before: int | None = None


class RevisionDetail(RevisionSummary):
    content: str


class RestoreRequest(BaseModel):
    # The revision the author is looking at as current; refused if it moved.
    expected_revision: int = Field(ge=1)


class PinRequest(BaseModel):
    pinned: bool


class RestoreResponse(BaseModel):
    changed: bool
    current_revision: int
    restored_from: int
