"""Idempotency receipts for MCP calls that change something (design 15.6).

A changing call sends an idempotency key, unique per intended change. Flow:

1. ``replay`` before doing anything: a stored receipt with the same tool and
   payload hash is returned as the result (``replayed: true``); the same key
   with a different payload is ``IDEMPOTENCY_CONFLICT``.
2. Make the change, then ``record`` the receipt in the same session.
3. ``commit_or_replay`` commits. If a concurrent call with the same key won
   the unique constraint first, this one rolls back and answers as a replay of
   the winner (or a conflict), so the change happens once.

Receipts hold IDs, revisions, and hashes, never manuscript text.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mcp_receipt import RETENTION_DAYS, McpReceipt
from app.services.library import LibraryError

logger = logging.getLogger("typecast.receipts")


def payload_hash(tool: str, payload: dict) -> str:
    canonical = json.dumps(
        {"tool": tool, "payload": payload}, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def replay(
    db: AsyncSession, grant_id: uuid.UUID, key: str, tool: str, digest: str
) -> dict | None:
    row = (
        await db.execute(
            select(McpReceipt).where(
                McpReceipt.grant_id == grant_id, McpReceipt.idempotency_key == key
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.tool != tool or row.payload_hash != digest:
        logger.warning("Idempotency key reused with a different payload by grant %s", grant_id)
        raise LibraryError(
            "IDEMPOTENCY_CONFLICT",
            "That idempotency_key was already used for a different change. Use a new key "
            "for each change, and the same key only to retry the same one.",
        )
    return {**row.result, "replayed": True}


def record(
    db: AsyncSession, grant_id: uuid.UUID, key: str, tool: str, digest: str, result: dict
) -> None:
    db.add(
        McpReceipt(
            grant_id=grant_id, idempotency_key=key, tool=tool, payload_hash=digest,
            result=result,
        )
    )


async def commit_or_replay(
    db: AsyncSession, grant_id: uuid.UUID, key: str, tool: str, digest: str
) -> dict | None:
    """Commit; None on success, else the concurrent winner's result."""
    try:
        await db.commit()
        return None
    except IntegrityError:
        await db.rollback()
        logger.info("Concurrent call with the same idempotency key for grant %s", grant_id)
        winner = await replay(db, grant_id, key, tool, digest)
        if winner is None:
            raise
        return winner


async def prune(db: AsyncSession, grant_id: uuid.UUID) -> None:
    """Drop this grant's receipts older than the retry horizon."""
    cutoff = datetime.now(UTC) - timedelta(days=RETENTION_DAYS)
    await db.execute(
        delete(McpReceipt).where(McpReceipt.grant_id == grant_id, McpReceipt.created_at < cutoff)
    )
    await db.commit()
