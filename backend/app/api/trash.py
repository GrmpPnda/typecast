"""The trash (docs/scene-history.md, part 4): list, restore, purge."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.models.trash import TrashItem, trash_days
from app.models.user import User
from app.services import trash

router = APIRouter()
logger = logging.getLogger("typecast.trash")


class TrashEntry(BaseModel):
    id: uuid.UUID
    kind: str
    target_id: uuid.UUID
    work_id: uuid.UUID
    work_title: str
    parent_id: uuid.UUID | None
    title: str
    detail: dict
    deleted_at: datetime
    purge_after: datetime
    inside_trashed_work: bool


class TrashList(BaseModel):
    days: int
    items: list[TrashEntry]


async def _owned(db: AsyncSession, user: User, trash_id: uuid.UUID) -> TrashItem:
    item = (
        await db.execute(
            select(TrashItem).where(TrashItem.id == trash_id, TrashItem.user_id == user.id)
        )
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Not in the trash")
    return item


@router.get("", response_model=TrashList)
async def list_trash(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return {"days": trash_days(), "items": await trash.list_items(db, user.id)}


@router.post("/{trash_id}/restore")
async def restore_item(
    trash_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    item = await _owned(db, user, trash_id)
    try:
        result = await trash.restore(db, item, user.id)
    except trash.TrashError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await db.commit()
    return result


@router.delete("/{trash_id}", status_code=204)
async def purge_item(
    trash_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete for good: the item and everything it holds, history included."""
    item = await _owned(db, user, trash_id)
    await trash.purge(db, item)
    await db.commit()


@router.delete("", status_code=204)
async def empty_trash(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    items = (
        await db.execute(select(TrashItem).where(TrashItem.user_id == user.id))
    ).scalars().all()
    # Works last: purging a work also removes the items inside it.
    for item in sorted(items, key=lambda i: i.kind == "work"):
        await trash.purge(db, item)
    await db.commit()
    logger.info("Trash emptied by %s (%d item(s))", user.id, len(items))
