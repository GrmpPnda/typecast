"""Revision history for scenes and sections (docs/scene-history.md, R7).

List, read, restore, and pin. Restoring writes a new revision and never
deletes one, and is refused on locked text like any other change. Path IDs
are covered by enforce_path_ownership; ``revision`` is a number within that
text, not an ID.
"""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.models.scene import Scene
from app.models.section import Section
from app.models.user import User
from app.schemas.revision import (
    PinRequest,
    RestoreRequest,
    RestoreResponse,
    RevisionDetail,
    RevisionList,
)
from app.services import revisions

router = APIRouter()
logger = logging.getLogger("typecast.revisions")


async def _target(db: AsyncSession, model, target_id: uuid.UUID):
    obj = (await db.execute(select(model).where(model.id == target_id))).scalar_one_or_none()
    if obj is None:
        raise HTTPException(status_code=404, detail=f"{model.__name__} not found")
    return obj


async def _list(db, obj, limit: int, before: int | None) -> dict:
    rows = await revisions.list_revisions(db, obj, limit=limit + 1, before=before)
    more = len(rows) > limit
    rows = rows[:limit]
    for row in rows:
        row["is_current"] = row["revision"] == obj.content_revision
    return {
        "current_revision": obj.content_revision,
        "retention": await revisions.retention_for(db, obj),
        "total": await revisions.count_revisions(db, obj),
        "items": rows,
        "next_before": rows[-1]["revision"] if more and rows else None,
    }


async def _detail(db, obj, revision: int) -> dict:
    try:
        row = await revisions.get_revision(db, obj, revision)
    except revisions.RevisionNotFoundError:
        raise HTTPException(status_code=404, detail="Revision not found") from None
    return {
        "revision": row.revision,
        "word_count": row.word_count,
        "content_hash": row.content_hash,
        "source": row.source,
        "reason": row.reason,
        "restored_from": row.restored_from,
        "pinned": row.pinned,
        "actor_user_id": row.actor_user_id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "is_current": row.revision == obj.content_revision,
        "content": row.content,
    }


async def _restore(db, obj, revision: int, data: RestoreRequest, user: User) -> dict:
    try:
        saved = await revisions.restore_revision(
            db, obj, revision, actor_id=user.id, expected_revision=data.expected_revision
        )
    except revisions.RevisionNotFoundError:
        raise HTTPException(status_code=404, detail="Revision not found") from None
    await db.commit()
    logger.info(
        "%s %s: revision %d restored as %d", type(obj).__name__, obj.id, revision, saved.revision
    )
    return {"changed": saved.changed, "current_revision": saved.revision, "restored_from": revision}


async def _pin(db, obj, revision: int, data: PinRequest) -> dict:
    try:
        await revisions.set_pinned(db, obj, revision, data.pinned)
    except revisions.RevisionNotFoundError:
        raise HTTPException(status_code=404, detail="Revision not found") from None
    await db.commit()
    return await _detail(db, obj, revision)


# --- scenes -------------------------------------------------------------------


@router.get("/scenes/{scene_id}/revisions", response_model=RevisionList)
async def list_scene_revisions(
    scene_id: uuid.UUID,
    limit: int = Query(50, ge=1, le=200),
    before: int | None = Query(None, ge=1),
    db: AsyncSession = Depends(get_db),
):
    return await _list(db, await _target(db, Scene, scene_id), limit, before)


@router.get("/scenes/{scene_id}/revisions/{revision}", response_model=RevisionDetail)
async def get_scene_revision(
    scene_id: uuid.UUID, revision: int, db: AsyncSession = Depends(get_db)
):
    return await _detail(db, await _target(db, Scene, scene_id), revision)


@router.post("/scenes/{scene_id}/revisions/{revision}/restore", response_model=RestoreResponse)
async def restore_scene_revision(
    scene_id: uuid.UUID,
    revision: int,
    data: RestoreRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await _restore(db, await _target(db, Scene, scene_id), revision, data, user)


@router.put("/scenes/{scene_id}/revisions/{revision}/pin", response_model=RevisionDetail)
async def pin_scene_revision(
    scene_id: uuid.UUID, revision: int, data: PinRequest, db: AsyncSession = Depends(get_db)
):
    return await _pin(db, await _target(db, Scene, scene_id), revision, data)


# --- sections -----------------------------------------------------------------


@router.get("/sections/{section_id}/revisions", response_model=RevisionList)
async def list_section_revisions(
    section_id: uuid.UUID,
    limit: int = Query(50, ge=1, le=200),
    before: int | None = Query(None, ge=1),
    db: AsyncSession = Depends(get_db),
):
    return await _list(db, await _target(db, Section, section_id), limit, before)


@router.get("/sections/{section_id}/revisions/{revision}", response_model=RevisionDetail)
async def get_section_revision(
    section_id: uuid.UUID, revision: int, db: AsyncSession = Depends(get_db)
):
    return await _detail(db, await _target(db, Section, section_id), revision)


@router.post(
    "/sections/{section_id}/revisions/{revision}/restore", response_model=RestoreResponse
)
async def restore_section_revision(
    section_id: uuid.UUID,
    revision: int,
    data: RestoreRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return await _restore(db, await _target(db, Section, section_id), revision, data, user)


@router.put("/sections/{section_id}/revisions/{revision}/pin", response_model=RevisionDetail)
async def pin_section_revision(
    section_id: uuid.UUID, revision: int, data: PinRequest, db: AsyncSession = Depends(get_db)
):
    return await _pin(db, await _target(db, Section, section_id), revision, data)
