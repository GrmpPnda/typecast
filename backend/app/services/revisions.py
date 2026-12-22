"""Revision history and locks for scene and section text.

This module is the only place that changes the text of a scene or section that
already exists (docs/scene-history.md, R2). Every save goes through
``save_content``, which in one statement and one transaction:

* refuses when the text is locked (the scene, its chapter, or its work),
* refuses when ``expected_revision`` is given and is no longer current,
* writes the text, its word count, and the next ``content_revision``,
* stores a full snapshot of the new text, and
* prunes old snapshots to the owner's retention limit.

Assigning ``scene.content`` or ``section.content`` on a row that already
exists raises (see app/models/_revision_events.py), so a new code path cannot
skip any of this by accident. New scenes and sections get revision 1
automatically when they are first flushed, whoever creates them.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, exists, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.models.chapter import Chapter
from app.models.revision import SceneRevision, SectionRevision
from app.models.scene import Scene
from app.models.section import Section
from app.models.user import User
from app.models.work import Work

logger = logging.getLogger("typecast.revisions")

DEFAULT_RETENTION = 50
MAX_RETENTION = 1000
UNLIMITED = 0
# Editor autosaves by the same account closer together than this fold into
# one revision (D16), so history records sessions rather than keystrokes.
COALESCE_WINDOW = timedelta(minutes=10)
MAX_REASON = 500

Target = Scene | Section


class ContentLockedError(Exception):
    """The text, or something containing it, is locked."""

    def __init__(self, level: str, action: str = "change"):
        self.level = level  # "scene", "chapter", or "work"
        self.action = action
        super().__init__(f"This {level} is locked. Unlock it in Typecast to {action} it.")


class RevisionConflictError(Exception):
    """The text changed since the caller read it."""

    def __init__(self, current_revision: int):
        self.current_revision = current_revision
        super().__init__(
            f"This text has changed since you opened it (now revision {current_revision})."
        )


class RevisionNotFoundError(Exception):
    pass


def content_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def word_count(text: str | None) -> int:
    return len(text.split()) if text else 0


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes for timezone=True columns; they are UTC.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _kind(obj: Target) -> tuple[type, type, str]:
    if isinstance(obj, Scene):
        return Scene, SceneRevision, "scene_id"
    if isinstance(obj, Section):
        return Section, SectionRevision, "section_id"
    raise TypeError(f"Revisions are kept for scenes and sections, not {type(obj).__name__}")


# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------

def _scene_unlocked_clause():
    """SQL true when a scene, its chapter, and its work are all unlocked."""
    chapter_locked = exists().where(
        Chapter.id == Scene.chapter_id, Chapter.locked_at.is_not(None)
    )
    work_locked = exists().where(
        Chapter.id == Scene.chapter_id,
        Work.id == Chapter.work_id,
        Work.locked_at.is_not(None),
    )
    return Scene.locked_at.is_(None) & ~chapter_locked & ~work_locked


def _section_unlocked_clause():
    work_locked = exists().where(Work.id == Section.work_id, Work.locked_at.is_not(None))
    return ~work_locked


async def scene_lock_level(db: AsyncSession, scene_id: uuid.UUID) -> str | None:
    """Which level locks this scene: "scene", "chapter", "work", or None."""
    row = (
        await db.execute(
            select(Scene.locked_at, Chapter.locked_at, Work.locked_at)
            .join(Chapter, Chapter.id == Scene.chapter_id)
            .join(Work, Work.id == Chapter.work_id)
            .where(Scene.id == scene_id)
        )
    ).one_or_none()
    if row is None:
        return None
    for level, locked_at in zip(("scene", "chapter", "work"), row, strict=True):
        if locked_at is not None:
            return level
    return None


async def chapter_lock_level(db: AsyncSession, chapter_id: uuid.UUID) -> str | None:
    row = (
        await db.execute(
            select(Chapter.locked_at, Work.locked_at)
            .join(Work, Work.id == Chapter.work_id)
            .where(Chapter.id == chapter_id)
        )
    ).one_or_none()
    if row is None:
        return None
    if row[0] is not None:
        return "chapter"
    if row[1] is not None:
        return "work"
    return None


async def work_lock_level(db: AsyncSession, work_id: uuid.UUID) -> str | None:
    locked_at = (
        await db.execute(select(Work.locked_at).where(Work.id == work_id))
    ).scalar_one_or_none()
    return "work" if locked_at is not None else None


async def scene_lock_levels(db: AsyncSession, scene_ids: list[uuid.UUID]) -> dict:
    """Lock level for many scenes in one query."""
    if not scene_ids:
        return {}
    rows = await db.execute(
        select(Scene.id, Scene.locked_at, Chapter.locked_at, Work.locked_at)
        .join(Chapter, Chapter.id == Scene.chapter_id)
        .join(Work, Work.id == Chapter.work_id)
        .where(Scene.id.in_(scene_ids))
    )
    levels = {}
    for scene_id, *stamps in rows:
        levels[scene_id] = next(
            (lvl for lvl, at in zip(("scene", "chapter", "work"), stamps, strict=True) if at),
            None,
        )
    return levels


async def ensure_scene_unlocked(db: AsyncSession, scene_id: uuid.UUID, action: str) -> None:
    level = await scene_lock_level(db, scene_id)
    if level:
        raise ContentLockedError(level, action)


async def ensure_chapter_unlocked(
    db: AsyncSession, chapter_id: uuid.UUID, action: str, *, scenes: bool = False
) -> None:
    """Refuse when the chapter or its work is locked; with ``scenes``, also any scene in it."""
    level = await chapter_lock_level(db, chapter_id)
    if level:
        raise ContentLockedError(level, action)
    if scenes:
        locked = (
            await db.execute(
                select(Scene.id)
                .where(Scene.chapter_id == chapter_id, Scene.locked_at.is_not(None))
                .limit(1)
            )
        ).first()
        if locked:
            raise ContentLockedError("scene", action)


async def ensure_work_unlocked(
    db: AsyncSession, work_id: uuid.UUID, action: str, *, contents: bool = False
) -> None:
    """Refuse when the work is locked; with ``contents``, also any chapter or scene in it."""
    if await work_lock_level(db, work_id):
        raise ContentLockedError("work", action)
    if contents:
        if (
            await db.execute(
                select(Chapter.id)
                .where(Chapter.work_id == work_id, Chapter.locked_at.is_not(None))
                .limit(1)
            )
        ).first():
            raise ContentLockedError("chapter", action)
        if (
            await db.execute(
                select(Scene.id)
                .join(Chapter, Chapter.id == Scene.chapter_id)
                .where(Chapter.work_id == work_id, Scene.locked_at.is_not(None))
                .limit(1)
            )
        ).first():
            raise ContentLockedError("scene", action)


def set_locked(obj: Scene | Chapter | Work, user_id: uuid.UUID, locked: bool) -> None:
    """Lock or unlock. Callers are app endpoints only; MCP never reaches this."""
    if locked:
        if obj.locked_at is None:
            obj.locked_at = _now()
            obj.locked_by = user_id
    else:
        obj.locked_at = None
        obj.locked_by = None
    logger.info(
        "%s %s %s by %s", type(obj).__name__, obj.id, "locked" if locked else "unlocked", user_id
    )


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------

def validate_retention(value: int | None) -> int | None:
    if value is None:
        return None
    if value == UNLIMITED or 1 <= value <= MAX_RETENTION:
        return value
    raise ValueError(f"Revisions kept must be 1 to {MAX_RETENTION}, or 0 for unlimited")


async def retention_for(db: AsyncSession, obj: Target) -> int:
    """The work's setting, else its owner's, else the default."""
    if isinstance(obj, Scene):
        stmt = (
            select(Work.revision_retention, User.revision_retention)
            .select_from(Chapter)
            .join(Work, Work.id == Chapter.work_id)
            .outerjoin(User, User.id == Work.user_id)
            .where(Chapter.id == obj.chapter_id)
        )
    else:
        stmt = (
            select(Work.revision_retention, User.revision_retention)
            .select_from(Work)
            .outerjoin(User, User.id == Work.user_id)
            .where(Work.id == obj.work_id)
        )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        return DEFAULT_RETENTION
    work_value, user_value = row
    if work_value is not None:
        return work_value
    if user_value is not None:
        return user_value
    return DEFAULT_RETENTION


async def _prune(db: AsyncSession, obj: Target, revision_model, fk: str) -> int:
    limit = await retention_for(db, obj)
    if limit == UNLIMITED:
        return 0
    fk_col = getattr(revision_model, fk)
    # Pinned revisions do not count toward the limit and are never pruned. The
    # current revision is the newest, so it always survives.
    stale = (
        await db.execute(
            select(revision_model.id)
            .where(fk_col == obj.id, revision_model.pinned.is_(False))
            .order_by(revision_model.revision.desc())
            .offset(limit)
        )
    ).scalars().all()
    if stale:
        await db.execute(delete(revision_model).where(revision_model.id.in_(stale)))
        logger.info("Pruned %d revision(s) of %s %s (keep %d)", len(stale), fk[:-3], obj.id, limit)
    return len(stale)


# ---------------------------------------------------------------------------
# Saving
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Saved:
    revision: int
    changed: bool
    coalesced: bool = False
    pruned: int = 0


async def save_content(
    db: AsyncSession,
    obj: Target,
    content: str,
    *,
    actor_id: uuid.UUID | None,
    source: str,
    expected_revision: int | None = None,
    reason: str | None = None,
    restored_from: int | None = None,
    edit_session: str | None = None,
) -> Saved:
    """Change a scene's or section's text, recording a revision. Does not commit.

    Raises ContentLockedError or RevisionConflictError without changing anything. With
    ``expected_revision`` None the write still cannot interleave with another
    one (the revision is incremented in the same statement), but it does not
    check what the caller last saw; app callers always pass it.
    """
    model, revision_model, fk = _kind(obj)
    content = content or ""
    reason = (reason or None) and reason[:MAX_REASON]
    current = obj.content_revision or 1

    if expected_revision is not None and expected_revision != current:
        # The caller's copy is stale, or ours is: let the database decide.
        current = (
            await db.execute(select(model.content_revision).where(model.id == obj.id))
        ).scalar_one()
        if expected_revision != current:
            raise RevisionConflictError(current)

    if content == (obj.content or ""):
        # Nothing changes, so there is nothing for a lock to stop.
        return Saved(revision=current, changed=False)

    now = _now()
    unlocked = _scene_unlocked_clause() if model is Scene else _section_unlocked_clause()
    guard = model.id == obj.id
    if expected_revision is not None:
        guard = guard & (model.content_revision == expected_revision)
    values = {
        "content": content,
        "content_revision": model.content_revision + 1,
        "updated_at": now,
    }
    has_word_count = hasattr(model, "word_count")  # scenes count words; sections do not
    if has_word_count:
        values["word_count"] = word_count(content)
    stmt = (
        update(model)
        .where(guard & unlocked)
        .values(**values)
        .returning(model.content_revision)
        .execution_options(synchronize_session=False)
    )
    new_revision = (await db.execute(stmt)).scalar_one_or_none()
    if new_revision is None:
        lock = await _lock_level(db, obj)
        if lock:
            raise ContentLockedError(lock)
        actual = (
            await db.execute(select(model.content_revision).where(model.id == obj.id))
        ).scalar_one_or_none()
        raise RevisionConflictError(actual or current)

    committed = [("content", content), ("content_revision", new_revision), ("updated_at", now)]
    if has_word_count:
        committed.append(("word_count", word_count(content)))
    for attr, value in committed:
        set_committed_value(obj, attr, value)

    edit_session = (edit_session or None) and edit_session[:64]
    coalesced = False
    if source == "editor" and edit_session:
        coalesced = await _coalesce(
            db, obj, revision_model, fk, content, new_revision, actor_id, edit_session, now
        )
    if not coalesced:
        db.add(
            revision_model(
                **{fk: obj.id},
                revision=new_revision,
                content=content,
                word_count=word_count(content),
                content_hash=content_hash(content),
                source=source,
                reason=reason,
                restored_from=restored_from,
                actor_user_id=actor_id,
                edit_session=edit_session if source == "editor" else None,
                created_at=now,
                updated_at=now,
            )
        )
        await db.flush()
    pruned = await _prune(db, obj, revision_model, fk)
    logger.info(
        "%s %s saved as revision %d (%s%s)",
        model.__name__, obj.id, new_revision, source,
        ", folded into the previous" if coalesced else "",
    )
    return Saved(revision=new_revision, changed=True, coalesced=coalesced, pruned=pruned)


async def _lock_level(db: AsyncSession, obj: Target) -> str | None:
    if isinstance(obj, Scene):
        return await scene_lock_level(db, obj.id)
    return await work_lock_level(db, obj.work_id)


async def _coalesce(
    db, obj, revision_model, fk, content, new_revision, actor_id, edit_session, now
) -> bool:
    """Fold an editor autosave into the latest revision when the same open
    editor made it within the quiet window. Another tab, another device, or a
    save over a conflict has its own session, so its text is never folded away.
    """
    fk_col = getattr(revision_model, fk)
    latest = (
        await db.execute(
            select(revision_model)
            .where(fk_col == obj.id)
            .order_by(revision_model.revision.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if (
        latest is None
        or latest.source != "editor"
        or latest.actor_user_id != actor_id
        or latest.edit_session != edit_session
        or latest.pinned
        or now - (_aware(latest.updated_at) or now) >= COALESCE_WINDOW
    ):
        return False
    restored = (
        await db.execute(
            select(revision_model.id)
            .where(fk_col == obj.id, revision_model.restored_from == latest.revision)
            .limit(1)
        )
    ).first()
    if restored:
        return False
    latest.revision = new_revision
    latest.content = content
    latest.word_count = word_count(content)
    latest.content_hash = content_hash(content)
    latest.updated_at = now
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

async def list_revisions(
    db: AsyncSession, obj: Target, *, limit: int = 100, before: int | None = None
) -> list:
    """Revision metadata, newest first. ``before`` pages back from a revision number."""
    _model, revision_model, fk = _kind(obj)
    fk_col = getattr(revision_model, fk)
    stmt = (
        select(
            revision_model.revision,
            revision_model.word_count,
            revision_model.content_hash,
            revision_model.source,
            revision_model.reason,
            revision_model.restored_from,
            revision_model.pinned,
            revision_model.actor_user_id,
            revision_model.created_at,
            revision_model.updated_at,
        )
        .where(fk_col == obj.id)
        .order_by(revision_model.revision.desc())
        .limit(limit)
    )
    if before is not None:
        stmt = stmt.where(revision_model.revision < before)
    return [row._asdict() for row in await db.execute(stmt)]


async def count_revisions(db: AsyncSession, obj: Target) -> int:
    _model, revision_model, fk = _kind(obj)
    return (
        await db.execute(
            select(func.count())
            .select_from(revision_model)
            .where(getattr(revision_model, fk) == obj.id)
        )
    ).scalar_one()


async def get_revision(db: AsyncSession, obj: Target, revision: int):
    _model, revision_model, fk = _kind(obj)
    row = (
        await db.execute(
            select(revision_model).where(
                getattr(revision_model, fk) == obj.id, revision_model.revision == revision
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise RevisionNotFoundError(revision)
    return row


async def restore_revision(
    db: AsyncSession,
    obj: Target,
    revision: int,
    *,
    actor_id: uuid.UUID | None,
    expected_revision: int | None,
) -> Saved:
    """Make an earlier revision current by saving its text as a new revision.

    Nothing is deleted or renumbered, so the text being replaced stays in the
    history. Locks apply as for any other save.
    """
    old = await get_revision(db, obj, revision)
    # Refused on locked text even when the text would not change, so the
    # history panel's Restore behaves the same whichever revision is chosen.
    lock = await _lock_level(db, obj)
    if lock:
        raise ContentLockedError(lock, "restore")
    return await save_content(
        db,
        obj,
        old.content,
        actor_id=actor_id,
        source="restore",
        expected_revision=expected_revision,
        reason=f"Restored revision {revision}",
        restored_from=revision,
    )


async def set_pinned(db: AsyncSession, obj: Target, revision: int, pinned: bool) -> None:
    row = await get_revision(db, obj, revision)
    row.pinned = pinned
    await db.flush()


async def ensure_baselines(db) -> int:
    """Give every scene and section without history a revision for its current text.

    Run after a restore or import of an archive made before history existed,
    so every text has a revision to compare against (R4). Takes a session or a
    connection: it uses only Core statements.
    """
    added = 0
    for model, revision_model, fk in (
        (Scene, SceneRevision, "scene_id"),
        (Section, SectionRevision, "section_id"),
    ):
        fk_col = getattr(revision_model, fk)
        rows = (
            await db.execute(
                select(model.id, model.content, model.content_revision).where(
                    ~exists().where(fk_col == model.id)
                )
            )
        ).all()
        if not rows:
            continue
        now = _now()
        values = []
        for target_id, content, revision in rows:
            content = content or ""
            values.append({
                "id": uuid.uuid4(),
                fk: target_id,
                "revision": revision or 1,
                "content": content,
                "word_count": word_count(content),
                "content_hash": content_hash(content),
                "source": "baseline",
                "pinned": False,
                "created_at": now,
                "updated_at": now,
            })
        await db.execute(insert(revision_model), values)
        added += len(values)
    if added:
        logger.info("Recorded baseline revisions for %d text(s)", added)
    return added
