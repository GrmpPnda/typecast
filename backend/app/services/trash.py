"""Move to trash, restore, and purge (docs/scene-history.md, part 4).

One trash item per delete. Its ``trash_id`` stamps the deleted row and every
live row inside it, so restoring brings back exactly what that delete took:
a chapter deleted with three scenes comes back with those three, and a scene
that was trashed on its own before stays in the trash.

Rules:

* Locks apply as before: nothing locked, or inside something locked, can be
  trashed (the endpoints check with ``ensure_*_unlocked``).
* Restoring needs the parent back first (a scene's chapter and work, a
  chapter's or section's work) and refuses a locked parent.
* A restored scene or chapter goes back to its old position, moving later
  ones down, as an insert would.
* Purging deletes the rows for good, with their revisions and comments (the
  database cascades). It happens after ``trash_days()`` or on request.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chapter import Chapter
from app.models.codex_association import CodexAssociation
from app.models.scene import Scene
from app.models.section import Section
from app.models.trash import TrashItem, trash_days
from app.models.work import Work
from app.services import revisions

logger = logging.getLogger("typecast.trash")

ALL = {"include_deleted": True}


class TrashError(Exception):
    """A restore that cannot happen yet, with a message for the author."""


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


async def _stamp(db: AsyncSession, model, where, trash_id, user_id, now) -> int:
    result = await db.execute(
        update(model)
        .where(where, model.deleted_at.is_(None))
        .values(deleted_at=now, deleted_by=user_id, trash_id=trash_id)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount or 0


def _item(user_id, kind, target_id, work_id, parent_id, title, detail, now) -> TrashItem:
    return TrashItem(
        id=uuid.uuid4(),
        user_id=user_id,
        kind=kind,
        target_id=target_id,
        work_id=work_id,
        parent_id=parent_id,
        title=(title or "")[:500],
        detail=detail,
        deleted_at=now,
        purge_after=now + timedelta(days=trash_days()),
    )


def _value(enum_or_str) -> str:
    return getattr(enum_or_str, "value", enum_or_str) or ""


def _label(section_type) -> str:
    return _value(section_type).replace("_", " ").capitalize()


def _opening(content: str | None, words: int = 8) -> str:
    """An untitled scene's first words, so the trash list says which one it is."""
    parts = (content or "").replace("#", " ").split()
    text = " ".join(parts[:words])
    return f"{text}…" if len(parts) > words else text


async def _words(db, where) -> int:
    return (
        await db.execute(select(func.coalesce(func.sum(Scene.word_count), 0)).where(where))
    ).scalar_one()


async def trash_scene(db: AsyncSession, scene: Scene, user_id: uuid.UUID) -> TrashItem:
    chapter = await db.get(Chapter, scene.chapter_id)
    now = _now()
    item = _item(
        user_id, "scene", scene.id, chapter.work_id, chapter.id,
        scene.title or _opening(scene.content),
        {"chapter_title": chapter.title, "sort_order": scene.sort_order,
         "words": scene.word_count or 0, "scenes": 1},
        now,
    )
    db.add(item)
    await db.flush()
    await _stamp(db, Scene, Scene.id == scene.id, item.id, user_id, now)
    logger.info("Scene %s moved to the trash (%s) by %s", scene.id, item.id, user_id)
    return item


async def trash_chapter(db: AsyncSession, chapter: Chapter, user_id: uuid.UUID) -> TrashItem:
    now = _now()
    scenes = (
        await db.execute(
            select(func.count()).select_from(Scene).where(Scene.chapter_id == chapter.id)
        )
    ).scalar_one()
    item = _item(
        user_id, "chapter", chapter.id, chapter.work_id, None, chapter.title,
        {"number": chapter.number, "sort_order": chapter.sort_order, "scenes": scenes,
         "words": await _words(db, Scene.chapter_id == chapter.id)},
        now,
    )
    db.add(item)
    await db.flush()
    await _stamp(db, Scene, Scene.chapter_id == chapter.id, item.id, user_id, now)
    await _stamp(db, Chapter, Chapter.id == chapter.id, item.id, user_id, now)
    logger.info("Chapter %s and %d scene(s) moved to the trash by %s", chapter.id, scenes, user_id)
    return item


async def trash_section(db: AsyncSession, section: Section, user_id: uuid.UUID) -> TrashItem:
    now = _now()
    item = _item(
        user_id, "section", section.id, section.work_id, None,
        section.title or _label(section.section_type),
        {"section_type": _value(section.section_type), "placement": _value(section.placement)},
        now,
    )
    db.add(item)
    await db.flush()
    await _stamp(db, Section, Section.id == section.id, item.id, user_id, now)
    logger.info("Section %s moved to the trash by %s", section.id, user_id)
    return item


async def trash_work(db: AsyncSession, work: Work, user_id: uuid.UUID) -> TrashItem:
    now = _now()
    chapter_ids = select(Chapter.id).where(Chapter.work_id == work.id).scalar_subquery()
    chapters = (
        await db.execute(
            select(func.count()).select_from(Chapter).where(Chapter.work_id == work.id)
        )
    ).scalar_one()
    item = _item(
        user_id, "work", work.id, work.id, None, work.title,
        {"author": work.author, "chapters": chapters,
         "words": await _words(db, Scene.chapter_id.in_(chapter_ids))},
        now,
    )
    db.add(item)
    await db.flush()
    await _stamp(db, Scene, Scene.chapter_id.in_(chapter_ids), item.id, user_id, now)
    await _stamp(db, Section, Section.work_id == work.id, item.id, user_id, now)
    await _stamp(db, Chapter, Chapter.work_id == work.id, item.id, user_id, now)
    await _stamp(db, Work, Work.id == work.id, item.id, user_id, now)
    logger.info("Work %s moved to the trash by %s", work.id, user_id)
    return item


# --- listing ----------------------------------------------------------------------------


async def list_items(db: AsyncSession, user_id: uuid.UUID) -> list[dict]:
    await purge_expired(db, user_id)
    rows = (
        await db.execute(
            select(TrashItem, Work.title, Work.deleted_at)
            .join(Work, Work.id == TrashItem.work_id)
            .where(TrashItem.user_id == user_id)
            .order_by(TrashItem.deleted_at.desc(), TrashItem.id)
            .execution_options(**ALL)
        )
    ).all()
    items = []
    for item, work_title, work_deleted in rows:
        items.append({
            "id": item.id,
            "kind": item.kind,
            "target_id": item.target_id,
            "work_id": item.work_id,
            "work_title": work_title,
            "parent_id": item.parent_id,
            "title": item.title,
            "detail": item.detail or {},
            "deleted_at": item.deleted_at,
            "purge_after": item.purge_after,
            # Inside a work that is itself in the trash: restore the work instead.
            "inside_trashed_work": item.kind != "work" and work_deleted is not None,
        })
    return items


# --- restore ----------------------------------------------------------------------------


async def _live(db, model, ident) -> bool:
    row = (await db.execute(select(model.id).where(model.id == ident))).first()
    return row is not None


async def restore(db: AsyncSession, item: TrashItem, user_id: uuid.UUID) -> dict:
    """Put back exactly what this item took. Does not commit."""
    if item.kind != "work" and not await _live(db, Work, item.work_id):
        raise TrashError("Its work is in the trash. Restore the work first.")
    if item.kind == "scene":
        if not await _live(db, Chapter, item.parent_id):
            raise TrashError("Its chapter is in the trash. Restore the chapter first.")
        await revisions.ensure_chapter_unlocked(db, item.parent_id, "restore scenes into")
        await _make_room(db, Scene, Scene.chapter_id == item.parent_id, item, Scene.id)
    elif item.kind == "chapter":
        await revisions.ensure_work_unlocked(db, item.work_id, "restore chapters into")
        await _make_room(db, Chapter, Chapter.work_id == item.work_id, item, Chapter.id)
    elif item.kind == "section":
        await revisions.ensure_work_unlocked(db, item.work_id, "restore sections into")

    restored = 0
    for model in (Work, Chapter, Section, Scene):
        result = await db.execute(
            update(model)
            .where(model.trash_id == item.id)
            .values(deleted_at=None, deleted_by=None, trash_id=None)
            .execution_options(synchronize_session=False)
        )
        restored += result.rowcount or 0
    await db.execute(delete(TrashItem).where(TrashItem.id == item.id))
    logger.info("Trash item %s (%s %s) restored by %s", item.id, item.kind, item.target_id, user_id)
    return {"kind": item.kind, "target_id": str(item.target_id), "work_id": str(item.work_id),
            "rows": restored}


async def _make_room(db, model, siblings, item: TrashItem, id_col) -> None:
    """Put the restored row back at its old position, moving later live ones down.

    The position is the one recorded at deletion, set explicitly: inserts while
    the row sat in the trash shift every row after them, trashed ones included,
    so the row's own sort_order may have drifted.
    """
    position = (item.detail or {}).get("sort_order")
    if position is None:
        return
    taken = (
        await db.execute(
            select(id_col).where(siblings, model.sort_order == position).limit(1)
        )
    ).first()
    if taken:
        await db.execute(
            update(model)
            .where(siblings, model.sort_order >= position, model.deleted_at.is_(None))
            .values(sort_order=model.sort_order + 1)
            .execution_options(synchronize_session=False)
        )
    await db.execute(
        update(model)
        .where(model.id == item.target_id)
        .values(sort_order=position)
        .execution_options(synchronize_session=False)
    )


# --- purge ------------------------------------------------------------------------------


async def purge(db: AsyncSession, item: TrashItem) -> None:
    """Delete this item's rows for good. Does not commit."""
    # Codex links name a work by ID with no foreign key, so remove them here.
    if item.kind == "work":
        await db.execute(
            delete(CodexAssociation).where(
                CodexAssociation.target_type == "work", CodexAssociation.target_id == item.target_id
            )
        )
    # Children first; database cascades take revisions, comments, and images.
    for model in (Scene, Section, Chapter, Work):
        await db.execute(
            delete(model).where(model.trash_id == item.id).execution_options(**ALL)
        )
    await db.execute(delete(TrashItem).where(TrashItem.id == item.id))
    logger.info("Trash item %s (%s %s) purged", item.id, item.kind, item.target_id)


async def purge_expired(db: AsyncSession, user_id: uuid.UUID | None = None) -> int:
    """Purge items past their date; one account's, or everyone's. Commits."""
    now = _now()
    stmt = select(TrashItem)
    if user_id is not None:
        stmt = stmt.where(TrashItem.user_id == user_id)
    due = [
        i for i in (await db.execute(stmt)).scalars().all()
        if _aware(i.purge_after) <= now
    ]
    for item in due:
        await purge(db, item)
    if due:
        await db.commit()
        logger.info("Purged %d expired trash item(s)", len(due))
    return len(due)
