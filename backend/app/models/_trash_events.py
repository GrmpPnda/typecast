"""Hide trashed rows from every ORM query (app/models/trash.py).

Each SELECT run through a Session gets a loader criterion per trashable model,
``deleted_at IS NULL``, covering the main query, joins, aliases, and
relationship loads. So a trashed scene is absent from lists, exports, reading
mode, search, word counts, the AI assistant's context, MCP reads, and the
ownership check (its ID answers 404 like any unknown ID), without each of
those having to remember.

Code that must see the trash opts out per statement with
``.execution_options(include_deleted=True)`` (app/services/trash.py).
Backups read through plain connections, not sessions, so they include trashed
rows and restore them still trashed.
"""

from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session, with_loader_criteria

from app.models.chapter import Chapter
from app.models.scene import Scene
from app.models.section import Section
from app.models.work import Work

TRASHABLE = (Work, Chapter, Scene, Section)


@event.listens_for(Session, "do_orm_execute")
def _hide_trash(state):
    if (
        not state.is_select
        or state.is_column_load
        or state.is_relationship_load
        or state.execution_options.get("include_deleted", False)
    ):
        return
    state.statement = state.statement.options(
        *(
            with_loader_criteria(model, lambda cls: cls.deleted_at.is_(None), include_aliases=True)
            for model in TRASHABLE
        )
    )
