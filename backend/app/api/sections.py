from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.models.section import Section, SectionPlacement
from app.models.user import User
from app.schemas.section import SectionCreate, SectionResponse, SectionUpdate
from app.services import revisions, trash

router = APIRouter()
logger = logging.getLogger("typecast.sections")


async def _with_locks(db: AsyncSession, sections: list[Section]) -> list[Section]:
    """Sections lock with their work."""
    work_levels: dict = {}
    for section in sections:
        if section.work_id not in work_levels:
            work_levels[section.work_id] = await revisions.work_lock_level(db, section.work_id)
        section.lock_level = work_levels[section.work_id]
    return sections


async def _load(db: AsyncSession, section_id: uuid.UUID) -> Section:
    section = (
        await db.execute(select(Section).where(Section.id == section_id))
    ).scalar_one_or_none()
    if section is None:
        raise HTTPException(status_code=404, detail="Section not found")
    return section


@router.get("/{work_id}/sections", response_model=list[SectionResponse])
async def list_sections(
    work_id: uuid.UUID,
    placement: SectionPlacement | None = Query(None),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Section).where(Section.work_id == work_id)
    if placement is not None:
        stmt = stmt.where(Section.placement == placement)
    return await _with_locks(db, list((await db.execute(stmt)).scalars().all()))


@router.get("/sections/{section_id}", response_model=SectionResponse)
async def get_section(section_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    return (await _with_locks(db, [await _load(db, section_id)]))[0]


@router.post("/{work_id}/sections", response_model=SectionResponse, status_code=201)
async def create_section(
    work_id: uuid.UUID,
    data: SectionCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await revisions.ensure_work_unlocked(db, work_id, "add sections to")
    section = Section(work_id=work_id, **data.model_dump())
    section._revision_actor = user.id
    db.add(section)
    await db.commit()
    await db.refresh(section)
    return (await _with_locks(db, [section]))[0]


@router.put("/sections/{section_id}", response_model=SectionResponse)
async def update_section(
    section_id: uuid.UUID,
    data: SectionUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Update a section. Text changes are versioned and refused in a locked work."""
    section = await _load(db, section_id)
    fields = data.model_dump(exclude_unset=True)
    expected = fields.pop("expected_revision", None)
    edit_session = fields.pop("edit_session", None)
    content = fields.pop("content", None)
    if "sort_order" in fields and fields["sort_order"] != section.sort_order:
        await revisions.ensure_work_unlocked(db, section.work_id, "reorder")
    for key, value in fields.items():
        if value is not None or key == "title":
            setattr(section, key, value)
    if content is not None:
        if expected is None:
            logger.warning("Section %s saved without expected_revision", section_id)
        await revisions.save_content(
            db, section, content, actor_id=user.id, source="editor",
            expected_revision=expected, edit_session=edit_session,
        )
    await db.commit()
    await db.refresh(section)
    return (await _with_locks(db, [section]))[0]


@router.delete("/sections/{section_id}", status_code=204)
async def delete_section(
    section_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Move the section to the trash."""
    section = await _load(db, section_id)
    await revisions.ensure_work_unlocked(db, section.work_id, "delete sections from")
    await trash.trash_section(db, section, user.id)
    await db.commit()
