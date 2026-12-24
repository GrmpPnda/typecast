from __future__ import annotations

import logging
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.models.chapter import Chapter
from app.models.scene import Scene
from app.models.user import User
from app.repositories.sqlalchemy_repo import SQLAlchemyRepository
from app.schemas.scene import SceneCreate, SceneResponse, SceneUpdate
from app.services import revisions, trash

router = APIRouter()
logger = logging.getLogger("typecast.scenes")


def get_scene_repo(db: AsyncSession = Depends(get_db)) -> SQLAlchemyRepository[Scene]:
    return SQLAlchemyRepository(db, Scene)


async def _with_locks(db: AsyncSession, scenes: list[Scene]) -> list[Scene]:
    """Attach each scene's effective lock (its own, its chapter's, or its work's)."""
    levels = await revisions.scene_lock_levels(db, [s.id for s in scenes])
    for scene in scenes:
        scene.lock_level = levels.get(scene.id)
    return scenes


async def _load(db: AsyncSession, scene_id: uuid.UUID) -> Scene:
    scene = (await db.execute(select(Scene).where(Scene.id == scene_id))).scalar_one_or_none()
    if scene is None:
        raise HTTPException(status_code=404, detail="Scene not found")
    return scene


@router.get("/chapters/{chapter_id}/scenes", response_model=list[SceneResponse])
async def list_scenes(chapter_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(Scene).where(Scene.chapter_id == chapter_id).order_by(Scene.sort_order)
    )
    return await _with_locks(db, list(result.scalars().all()))


@router.get("/scenes/{scene_id}", response_model=SceneResponse)
async def get_scene(scene_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    return (await _with_locks(db, [await _load(db, scene_id)]))[0]


@router.post("/chapters/{chapter_id}/scenes", response_model=SceneResponse, status_code=201)
async def create_scene(
    chapter_id: uuid.UUID,
    data: SceneCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    chapter = (
        await db.execute(select(Chapter).where(Chapter.id == chapter_id))
    ).scalar_one_or_none()
    if chapter is None:
        raise HTTPException(status_code=404, detail="Chapter not found")
    await revisions.ensure_chapter_unlocked(db, chapter_id, "add scenes to")

    await db.execute(
        update(Scene)
        .where(Scene.chapter_id == chapter_id)
        .where(Scene.sort_order >= data.sort_order)
        .values(sort_order=Scene.sort_order + 1)
    )

    scene = Scene(
        chapter_id=chapter_id,
        title=data.title,
        content=data.content or "",
        notes=data.notes or "",
        sort_order=data.sort_order,
        word_count=revisions.word_count(data.content),
        status=data.status,
        pov_character=data.pov_character,
    )
    scene._revision_actor = user.id
    db.add(scene)
    await db.commit()
    await db.refresh(scene)
    return (await _with_locks(db, [scene]))[0]


@router.put("/scenes/{scene_id}", response_model=SceneResponse)
async def update_scene(
    scene_id: uuid.UUID,
    data: SceneUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Update a scene. Text changes are versioned and refused on a locked scene.

    Metadata (title, status, point of view, notes) stays editable while locked;
    moving the scene (sort_order) does not.
    """
    scene = await _load(db, scene_id)
    fields = data.model_dump(exclude_unset=True)
    expected = fields.pop("expected_revision", None)
    edit_session = fields.pop("edit_session", None)
    content = fields.pop("content", None)

    if "sort_order" in fields and fields["sort_order"] != scene.sort_order:
        await revisions.ensure_scene_unlocked(db, scene_id, "move")
    for key, value in fields.items():
        if value is not None or key in ("title", "pov_character"):
            setattr(scene, key, value)

    if content is not None:
        if expected is None:
            logger.warning("Scene %s saved without expected_revision", scene_id)
        await revisions.save_content(
            db, scene, content, actor_id=user.id, source="editor",
            expected_revision=expected, edit_session=edit_session,
        )
    await db.commit()
    await db.refresh(scene)
    return (await _with_locks(db, [scene]))[0]


@router.post("/scenes/{scene_id}/split", response_model=list[SceneResponse])
async def split_scene(
    scene_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Split a scene at the first horizontal rule (---). Returns both scenes."""
    scene = await _load(db, scene_id)
    await revisions.ensure_scene_unlocked(db, scene_id, "split")

    content = scene.content or ""
    parts = re.split(r'\n---\n|\n\*\*\*\n|\n___\n', content, maxsplit=1)
    if len(parts) < 2:
        for sep in ['\n---', '---\n', '---']:
            if sep in content:
                idx = content.index(sep)
                parts = [content[:idx], content[idx + len(sep):]]
                break
    if len(parts) < 2:
        raise HTTPException(status_code=400, detail="No scene break found")

    before = parts[0].strip()
    after = parts[1].strip()

    await db.execute(
        update(Scene)
        .where(Scene.chapter_id == scene.chapter_id)
        .where(Scene.sort_order > scene.sort_order)
        .values(sort_order=Scene.sort_order + 1)
    )
    # The first half keeps the scene and its history; the second half is a new
    # scene whose history starts here.
    await revisions.save_content(
        db, scene, before, actor_id=user.id, source="split",
        reason="Split; the rest moved to a new scene",
    )
    new_scene = Scene(
        chapter_id=scene.chapter_id,
        content=after,
        sort_order=scene.sort_order + 1,
        word_count=revisions.word_count(after),
        status=scene.status,
    )
    new_scene._revision_source = "split"
    new_scene._revision_actor = user.id
    db.add(new_scene)
    await db.commit()
    await db.refresh(scene)
    await db.refresh(new_scene)
    return await _with_locks(db, [scene, new_scene])


@router.delete("/scenes/{scene_id}", status_code=204)
async def delete_scene(
    scene_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Move the scene to the trash, with its history and comments."""
    scene = await _load(db, scene_id)
    await revisions.ensure_scene_unlocked(db, scene_id, "delete")
    await trash.trash_scene(db, scene, user.id)
    await db.commit()


@router.post("/scenes/{scene_id}/lock", response_model=SceneResponse)
async def lock_scene(
    scene_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    scene = await _load(db, scene_id)
    revisions.set_locked(scene, user.id, True)
    await db.commit()
    await db.refresh(scene)
    return (await _with_locks(db, [scene]))[0]


@router.delete("/scenes/{scene_id}/lock", response_model=SceneResponse)
async def unlock_scene(
    scene_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Clear this scene's own lock. A chapter or work lock still applies."""
    scene = await _load(db, scene_id)
    revisions.set_locked(scene, user.id, False)
    await db.commit()
    await db.refresh(scene)
    return (await _with_locks(db, [scene]))[0]
