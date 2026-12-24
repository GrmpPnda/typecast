"""Review comments written by an AI integration (MCP Phase 2b, design 15.4).

``add_comments`` stores a batch of comments on one scene, or none of them.
Each anchor must match the scene's exact Markdown, once, at the revision the
caller read; there is no fuzzy matching. Comments never change the prose, so
they are allowed on locked scenes (D21); applying a suggestion is the author's
action in the app, and stays blocked while locked.

Retries are safe: the call carries an idempotency key, and its receipt is
written in the same transaction (app/services/receipts.py).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chapter import Chapter
from app.models.comment import Comment
from app.models.integration_grant import IntegrationGrant
from app.models.scene import Scene
from app.models.user import User
from app.models.work import Work
from app.services import receipts
from app.services.library import LibraryError, not_found

logger = logging.getLogger("typecast.review")

TOOL = "add_comments"
MAX_COMMENTS = 50
MAX_ANCHOR = 2048
MAX_TEXT = 8192
DEFAULT_AUTHOR = "AI integration"


@dataclass(frozen=True)
class NewComment:
    anchor_text: str
    content: str
    suggestion: str | None = None
    anchor_from: int | None = None
    anchor_to: int | None = None

    def canonical(self) -> dict:
        return {
            "anchor_text": self.anchor_text,
            "content": self.content,
            "suggestion": self.suggestion,
            "anchor_from": self.anchor_from,
            "anchor_to": self.anchor_to,
        }


def locate(content: str, comment: NewComment, index: int) -> tuple[int, int]:
    """Code-point span of the anchor in ``content``, exactly, or a LibraryError."""
    anchor = comment.anchor_text
    if comment.anchor_from is not None or comment.anchor_to is not None:
        start, end = comment.anchor_from, comment.anchor_to
        if start is None or end is None or not 0 <= start < end <= len(content):
            raise LibraryError(
                "INVALID_ARGUMENT",
                "anchor_from and anchor_to go together, as code points within the scene.",
                comment_index=index,
            )
        if content[start:end] != anchor:
            raise LibraryError(
                "ANCHOR_NOT_FOUND",
                "The text at anchor_from..anchor_to is not anchor_text. Read the scene again.",
                comment_index=index,
            )
        return start, end
    first = content.find(anchor)
    if first < 0:
        raise LibraryError(
            "ANCHOR_NOT_FOUND",
            "anchor_text does not appear in the scene exactly as given.",
            comment_index=index,
        )
    if content.find(anchor, first + 1) >= 0:
        raise LibraryError(
            "ANCHOR_AMBIGUOUS",
            "anchor_text appears more than once; give anchor_from and anchor_to, "
            "or a longer anchor.",
            comment_index=index,
            occurrences=content.count(anchor),
        )
    return first, first + len(anchor)


async def _hold_grant(db: AsyncSession, grant_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Lock the grant row for this transaction and check it still allows comments.

    The token was checked when the request arrived; the author may have revoked
    the grant or switched comments off since. A no-op conditional UPDATE takes
    the row lock (PostgreSQL) or the write lock (SQLite), so a revoke or a
    permission change either committed first, and this refuses, or waits until
    these comments are committed. Either order is well defined.
    """
    held = await db.execute(
        update(IntegrationGrant)
        .where(
            IntegrationGrant.id == grant_id,
            IntegrationGrant.user_id == user_id,
            IntegrationGrant.revoked_at.is_(None),
        )
        .values(updated_at=IntegrationGrant.updated_at)
        .execution_options(synchronize_session=False)
    )
    row = None
    if held.rowcount == 1:
        row = (
            await db.execute(
                select(IntegrationGrant.scopes, IntegrationGrant.expires_at, User.is_active)
                .join(User, User.id == IntegrationGrant.user_id)
                .where(IntegrationGrant.id == grant_id)
            )
        ).one_or_none()
    expired = row is not None and row.expires_at is not None and (
        _aware(row.expires_at) <= datetime.now(UTC)
    )
    if row is None or expired or not row.is_active or "comments:write" not in (row.scopes or []):
        await db.rollback()
        logger.warning("add_comments refused for grant %s: no longer allowed to comment", grant_id)
        raise LibraryError(
            "FORBIDDEN",
            "This integration is not allowed to add comments. The author can switch it on "
            "in Typecast Settings.",
        )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def add_comments(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    grant_id: uuid.UUID,
    scene_id: uuid.UUID,
    expected_revision: int,
    idempotency_key: str,
    comments: list[NewComment],
) -> dict:
    """Store every comment or none. Commits. Raises LibraryError with a contract code."""
    if not 1 <= len(comments) <= MAX_COMMENTS:
        raise LibraryError("INVALID_ARGUMENT", f"Send 1 to {MAX_COMMENTS} comments.")
    payload = {
        "scene_id": str(scene_id),
        "expected_revision": expected_revision,
        "comments": [c.canonical() for c in comments],
    }
    digest = receipts.payload_hash(TOOL, payload)

    # Everything below runs in one transaction, and each check that matters is
    # re-made here rather than trusted from token verification:
    # 1. the grant: still active, still this account's, still allowed to comment;
    # 2. the scene: still this account's;
    # 3. only then a stored result for a retried key;
    # 4. the scene still at the revision the caller read.
    await _hold_grant(db, grant_id, user_id)
    row = (
        await db.execute(
            select(Scene.id, Scene.chapter_id, Chapter.work_id)
            .join(Chapter, Chapter.id == Scene.chapter_id)
            .join(Work, Work.id == Chapter.work_id)
            .where(Scene.id == scene_id, Work.user_id == user_id)
        )
    ).one_or_none()
    if row is None:
        await db.rollback()
        raise not_found("scene")
    try:
        replay = await receipts.replay(db, grant_id, idempotency_key, TOOL, digest)
    except LibraryError:
        await db.rollback()
        raise
    if replay is not None:
        await db.rollback()  # releases the grant hold; nothing was written
        logger.info("add_comments replayed for grant %s (key reused)", grant_id)
        return replay

    # Hold the scene at the revision the caller read until this commits: a
    # no-op conditional UPDATE takes the row lock on PostgreSQL and the write
    # lock on SQLite, so a concurrent save either finishes first (and this
    # fails as stale) or waits for these comments.
    held = await db.execute(
        update(Scene)
        .where(Scene.id == scene_id, Scene.content_revision == expected_revision)
        .values(content_revision=Scene.content_revision, updated_at=Scene.updated_at)
        .execution_options(synchronize_session=False)
    )
    if held.rowcount != 1:
        current = (
            await db.execute(select(Scene.content_revision).where(Scene.id == scene_id))
        ).scalar_one()
        await db.rollback()
        raise LibraryError(
            "REVISION_CONFLICT",
            "The scene changed since you read it. Read it again and re-anchor.",
            current_revision=current,
        )
    content = (
        await db.execute(select(Scene.content).where(Scene.id == scene_id))
    ).scalar_one() or ""

    spans = []
    for index, comment in enumerate(comments):
        try:
            spans.append(locate(content, comment, index))
        except LibraryError:
            await db.rollback()
            raise

    label = (
        await db.execute(select(IntegrationGrant.label).where(IntegrationGrant.id == grant_id))
    ).scalar_one_or_none() or DEFAULT_AUTHOR
    created = []
    for comment, (start, end) in zip(comments, spans, strict=True):
        obj = Comment(
            id=uuid.uuid4(),
            scene_id=scene_id,
            anchor_text=comment.anchor_text,
            anchor_from=start,
            anchor_to=end,
            content=comment.content,
            suggestion=comment.suggestion,
            author=label[:200],
            source="mcp",
            grant_id=grant_id,
            anchor_revision=expected_revision,
        )
        db.add(obj)
        created.append(obj)

    result = {
        "scene_id": str(scene_id),
        "revision": expected_revision,
        "count": len(created),
        "comments": [
            {"id": str(c.id), "anchor_from": c.anchor_from, "anchor_to": c.anchor_to}
            for c in created
        ],
        "editor_path": f"/work/{row.work_id}/chapter/{row.chapter_id}",
        "replayed": False,
    }
    receipts.record(db, grant_id, idempotency_key, TOOL, digest, result)
    stored = await receipts.commit_or_replay(db, grant_id, idempotency_key, TOOL, digest)
    if stored is not None:
        return stored
    await receipts.prune(db, grant_id)
    logger.info(
        "add_comments: %d comment(s) on scene %s at revision %d for grant %s",
        len(created), scene_id, expected_revision, grant_id,
    )
    return result

