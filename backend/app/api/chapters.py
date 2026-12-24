from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.models.chapter import Chapter
from app.models.user import User
from app.repositories.sqlalchemy_repo import SQLAlchemyRepository
from app.schemas.chapter import (
    ChapterCreate,
    ChapterReorder,
    ChapterResponse,
    ChapterUpdate,
)
from app.services import revisions, trash

router = APIRouter()

FRONT_MATTER_TITLES = {
    "half title", "title page", "copyright", "dedication", "epigraph",
    "table of contents", "foreword", "preface", "acknowledgments",
    "acknowledgements", "introduction", "prologue",
}
BACK_MATTER_TITLES = {
    "epilogue", "afterword", "appendix", "glossary", "bibliography",
    "about the author", "also by", "colophon", "index",
}


def _classify_title(title: str | None) -> str:
    t = (title or "").lower().strip()
    if t in FRONT_MATTER_TITLES:
        return "front"
    if t in BACK_MATTER_TITLES:
        return "back"
    return "body"


def get_repo(db: AsyncSession = Depends(get_db)) -> SQLAlchemyRepository[Chapter]:
    return SQLAlchemyRepository(db, Chapter)


async def _with_locks(db: AsyncSession, chapters: list[Chapter]) -> list[Chapter]:
    """Attach each chapter's effective lock: its own, else its work's."""
    work_locked: dict = {}
    for chapter in chapters:
        if chapter.work_id not in work_locked:
            work_locked[chapter.work_id] = bool(
                await revisions.work_lock_level(db, chapter.work_id)
            )
        chapter.lock_level = (
            "chapter" if chapter.locked_at else ("work" if work_locked[chapter.work_id] else None)
        )
    return chapters


async def _load(db: AsyncSession, chapter_id: uuid.UUID) -> Chapter:
    chapter = (
        await db.execute(select(Chapter).where(Chapter.id == chapter_id))
    ).scalar_one_or_none()
    if chapter is None:
        raise HTTPException(status_code=404, detail="Chapter not found")
    return chapter


@router.get("/{work_id}/chapters", response_model=list[ChapterResponse])
async def list_chapters(
    work_id: uuid.UUID,
    repo: SQLAlchemyRepository[Chapter] = Depends(get_repo),
    db: AsyncSession = Depends(get_db),
):
    return await _with_locks(db, await repo.get_all(work_id=work_id))


@router.get("/chapters/{chapter_id}", response_model=ChapterResponse)
async def get_chapter(chapter_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    return (await _with_locks(db, [await _load(db, chapter_id)]))[0]


@router.post("/{work_id}/chapters", response_model=ChapterResponse, status_code=201)
async def create_chapter(
    work_id: uuid.UUID,
    data: ChapterCreate,
    db: AsyncSession = Depends(get_db),
):
    await revisions.ensure_work_unlocked(db, work_id, "add chapters to")
    result = await db.execute(
        select(Chapter).where(Chapter.work_id == work_id)
    )
    existing = sorted(result.scalars().all(), key=lambda c: c.sort_order)

    classification = _classify_title(data.title)

    if classification == "front":
        first_body = next(
            (c for c in existing if _classify_title(c.title) == "body"), None
        )
        if first_body is not None:
            insert_at = first_body.sort_order
        else:
            insert_at = (existing[-1].sort_order + 1) if existing else 0
    elif classification == "back":
        insert_at = (existing[-1].sort_order + 1) if existing else 0
    else:
        last_body = None
        for c in existing:
            if _classify_title(c.title) in ("body", "front"):
                last_body = c
        first_back = next(
            (c for c in existing if _classify_title(c.title) == "back"), None
        )
        if first_back is not None:
            insert_at = first_back.sort_order
        elif last_body is not None:
            insert_at = last_body.sort_order + 1
        else:
            insert_at = (existing[-1].sort_order + 1) if existing else 0

    for ch in existing:
        if ch.sort_order >= insert_at:
            ch.sort_order += 1

    chapter = Chapter(
        work_id=work_id,
        sort_order=insert_at,
        **data.model_dump(exclude={"sort_order"}),
    )
    db.add(chapter)
    await db.commit()
    await db.refresh(chapter)
    return (await _with_locks(db, [chapter]))[0]


@router.put("/chapters/{chapter_id}", response_model=ChapterResponse)
async def update_chapter(
    chapter_id: uuid.UUID,
    data: ChapterUpdate,
    db: AsyncSession = Depends(get_db),
):
    """Update chapter details. Title, synopsis, and notes stay editable while
    locked; moving or renumbering does not."""
    chapter = await _load(db, chapter_id)
    fields = data.model_dump(exclude_unset=True)
    if any(
        key in fields and fields[key] != getattr(chapter, key) for key in ("sort_order", "number")
    ):
        await revisions.ensure_chapter_unlocked(db, chapter_id, "move")
    for key, value in fields.items():
        setattr(chapter, key, value)
    await db.commit()
    await db.refresh(chapter)
    return (await _with_locks(db, [chapter]))[0]


@router.delete("/chapters/{chapter_id}", status_code=204)
async def delete_chapter(
    chapter_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Move the chapter and its scenes to the trash."""
    chapter = await _load(db, chapter_id)
    await revisions.ensure_chapter_unlocked(db, chapter_id, "delete", scenes=True)
    await trash.trash_chapter(db, chapter, user.id)
    await db.commit()


@router.post("/chapters/{chapter_id}/lock", response_model=ChapterResponse)
async def lock_chapter(
    chapter_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Lock the chapter and, through it, every scene in it."""
    chapter = await _load(db, chapter_id)
    revisions.set_locked(chapter, user.id, True)
    await db.commit()
    await db.refresh(chapter)
    return (await _with_locks(db, [chapter]))[0]


@router.delete("/chapters/{chapter_id}/lock", response_model=ChapterResponse)
async def unlock_chapter(
    chapter_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Clear the chapter's own lock. Scene locks and a work lock still apply."""
    chapter = await _load(db, chapter_id)
    revisions.set_locked(chapter, user.id, False)
    await db.commit()
    await db.refresh(chapter)
    return (await _with_locks(db, [chapter]))[0]


@router.put("/{work_id}/chapters/reorder", response_model=list[ChapterResponse])
async def reorder_chapters(
    work_id: uuid.UUID,
    data: ChapterReorder,
    db: AsyncSession = Depends(get_db),
):
    await revisions.ensure_work_unlocked(db, work_id, "reorder")
    repo = SQLAlchemyRepository(db, Chapter)
    chapters = await repo.get_all(work_id=work_id)
    by_id = {ch.id: ch for ch in chapters}
    for item in data.chapters:
        ch = by_id.get(item.id)
        if ch is None:
            continue
        moved = ch.sort_order != item.sort_order or (
            item.number is not None and ch.number != item.number
        )
        if moved and ch.locked_at is not None:
            raise revisions.ContentLockedError("chapter", "move")
        ch.sort_order = item.sort_order
        if item.number is not None:
            ch.number = item.number
    await db.commit()
    result = await repo.get_all(work_id=work_id)
    result.sort(key=lambda c: c.sort_order)
    return await _with_locks(db, result)
