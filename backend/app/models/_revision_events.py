"""Keep scene and section text changes on the revision path.

Two session-level rules, registered when app.models is imported:

* Assigning ``content`` on a scene or section that already exists in the
  database raises. The only supported way to change it is
  app.services.revisions.save_content, which writes through a conditional
  UPDATE and never assigns the attribute, so it is unaffected. This turns a
  forgotten code path into a loud failure instead of silent unversioned,
  unlocked writes.
* A scene or section inserted without history gets revision 1 in the same
  flush, whoever created it (REST, AI tools, import, split). Set
  ``obj._revision_source`` / ``obj._revision_actor`` before the flush to
  attribute it; the defaults are "created" and no account.
"""

from __future__ import annotations

import hashlib
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.models.revision import SceneRevision, SectionRevision
from app.models.scene import Scene
from app.models.section import Section


class DirectContentWriteError(RuntimeError):
    pass


# Source for first revisions created inside a `creating(...)` block, for code
# that creates scenes through a generic repository and cannot tag each object.
_creation_source: ContextVar[str | None] = ContextVar("revision_creation_source", default=None)


@contextmanager
def creating(source: str):
    token = _creation_source.set(source)
    try:
        yield
    finally:
        _creation_source.reset(token)


def _guard(target, value, oldvalue, initiator):
    state = inspect(target)
    if state.persistent or state.detached:
        raise DirectContentWriteError(
            f"{type(target).__name__}.content changed directly; use "
            "app.services.revisions.save_content so the change is versioned and lock-checked"
        )
    return value


for _model in (Scene, Section):
    event.listen(_model.content, "set", _guard, retval=True)


@event.listens_for(Session, "before_flush")
def _first_revision(session, flush_context, instances):
    for obj in list(session.new):
        if isinstance(obj, Scene):
            revision_model, fk = SceneRevision, "scene_id"
        elif isinstance(obj, Section):
            revision_model, fk = SectionRevision, "section_id"
        else:
            continue
        if getattr(obj, "_revision_recorded", False):
            continue
        if obj.id is None:
            obj.id = uuid.uuid4()
        if obj.content_revision is None:
            obj.content_revision = 1
        content = obj.content or ""
        session.add(
            revision_model(
                **{fk: obj.id},
                revision=obj.content_revision,
                content=content,
                word_count=len(content.split()),
                content_hash="sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest(),
                source=getattr(obj, "_revision_source", None)
                or _creation_source.get()
                or "created",
                actor_user_id=getattr(obj, "_revision_actor", None),
            )
        )
        obj._revision_recorded = True
