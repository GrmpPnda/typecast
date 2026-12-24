"""Scene and section revision history (docs/scene-history.md, R1 to R9)."""

from __future__ import annotations

from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select

from app.models._revision_events import DirectContentWriteError
from app.models.revision import SceneRevision
from app.models.scene import Scene
from app.services import revisions


@pytest_asyncio.fixture
async def work(client):
    resp = await client.post("/api/works/", json={"title": "Book", "author": "Auth"})
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest_asyncio.fixture
async def chapter(client, work):
    resp = await client.post(f"/api/{work['id']}/chapters", json={"title": "One"})
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest_asyncio.fixture
async def scene(client, chapter):
    resp = await client.post(
        f"/api/chapters/{chapter['id']}/scenes", json={"content": "First draft."}
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest_asyncio.fixture
async def me_client(session_factory, test_user):
    """A client whose account is loaded in the request's own session, as in
    production, so endpoints that change the account can save it."""
    from collections.abc import AsyncGenerator

    from fastapi import Depends
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.api.deps import get_current_user
    from app.db.engine import get_db
    from app.main import create_app
    from app.models.user import User

    app = create_app()

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    async def current(db: AsyncSession = Depends(get_db)):
        return await db.get(User, test_user.id)

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = current
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


@pytest.fixture
def no_coalescing(monkeypatch):
    """Every editor save becomes its own revision."""
    monkeypatch.setattr(revisions, "COALESCE_WINDOW", timedelta(0))


async def _save(client, scene_id, content, expected, session=None):
    body = {"content": content, "expected_revision": expected}
    if session:
        body["edit_session"] = session
    return await client.put(f"/api/scenes/{scene_id}", json=body)


async def _history(client, scene_id, **params):
    resp = await client.get(f"/api/scenes/{scene_id}/revisions", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _assert_history_matches_text(session_factory):
    """Every scene's current text is stored as its current revision."""
    async with session_factory() as db:
        scenes = (await db.execute(select(Scene))).scalars().all()
        for scene in scenes:
            row = (
                await db.execute(
                    select(SceneRevision).where(
                        SceneRevision.scene_id == scene.id,
                        SceneRevision.revision == scene.content_revision,
                    )
                )
            ).scalar_one_or_none()
            assert row is not None, f"scene {scene.id} has no revision {scene.content_revision}"
            assert row.content == scene.content
            assert row.content_hash == revisions.content_hash(scene.content)


# --- R1, R4: every text has history from the start ----------------------------------


async def test_a_new_scene_starts_at_revision_1(client, scene):
    assert scene["content_revision"] == 1
    history = await _history(client, scene["id"])
    assert history["current_revision"] == 1
    assert history["total"] == 1
    item = history["items"][0]
    assert item["revision"] == 1 and item["source"] == "created" and item["is_current"]
    assert item["word_count"] == 2


async def test_each_save_is_a_revision_and_the_text_is_kept_exactly(
    client, scene, no_coalescing, session_factory
):
    text = 'Line one\r\nLine "two" \\ with 🦊 and Straße.\n'
    resp = await _save(client, scene["id"], text, 1)
    assert resp.status_code == 200, resp.text
    assert resp.json()["content_revision"] == 2
    got = await client.get(f"/api/scenes/{scene['id']}/revisions/2")
    assert got.status_code == 200
    assert got.json()["content"] == text
    assert got.json()["source"] == "editor"
    old = await client.get(f"/api/scenes/{scene['id']}/revisions/1")
    assert old.json()["content"] == "First draft."
    await _assert_history_matches_text(session_factory)


async def test_saving_the_same_text_adds_no_revision(client, scene):
    resp = await _save(client, scene["id"], "First draft.", 1)
    assert resp.status_code == 200
    assert resp.json()["content_revision"] == 1
    assert (await _history(client, scene["id"]))["total"] == 1


async def test_metadata_changes_add_no_revision(client, scene):
    resp = await client.put(f"/api/scenes/{scene['id']}", json={"title": "Night", "notes": "n"})
    assert resp.status_code == 200
    assert resp.json()["content_revision"] == 1
    assert (await _history(client, scene["id"]))["total"] == 1


# --- R2: stale writes are refused ---------------------------------------------------------


async def test_a_stale_save_is_refused_and_changes_nothing(client, scene, no_coalescing):
    assert (await _save(client, scene["id"], "Tab A.", 1)).status_code == 200
    resp = await _save(client, scene["id"], "Tab B, from an old copy.", 1)
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "REVISION_CONFLICT" and body["current_revision"] == 2
    current = (await client.get(f"/api/scenes/{scene['id']}")).json()
    assert current["content"] == "Tab A." and current["content_revision"] == 2


async def test_concurrent_sessions_cannot_both_win(session_factory, scene):
    """The check and the write are one statement, so two writers that read the
    same revision cannot both succeed."""
    async with session_factory() as a, session_factory() as b:
        scene_a = await a.get(Scene, _uuid(scene["id"]))
        scene_b = await b.get(Scene, _uuid(scene["id"]))
        await revisions.save_content(a, scene_a, "A", actor_id=None, source="editor",
                                     expected_revision=1)
        await a.commit()
        with pytest.raises(revisions.RevisionConflictError) as exc:
            await revisions.save_content(b, scene_b, "B", actor_id=None, source="editor",
                                         expected_revision=1)
        assert exc.value.current_revision == 2


async def test_a_write_without_expected_revision_still_increments_atomically(
    session_factory, scene
):
    """Internal callers that pass no expected revision cannot reuse a number."""
    async with session_factory() as a, session_factory() as b:
        scene_a = await a.get(Scene, _uuid(scene["id"]))
        scene_b = await b.get(Scene, _uuid(scene["id"]))
        assert (await revisions.save_content(a, scene_a, "A", actor_id=None,
                                             source="ai_chat")).revision == 2
        await a.commit()
        assert (await revisions.save_content(b, scene_b, "B", actor_id=None,
                                             source="ai_chat")).revision == 3
        await b.commit()
    await _assert_history_matches_text(session_factory)


async def test_scene_text_cannot_be_assigned_directly(session_factory, scene):
    async with session_factory() as db:
        obj = await db.get(Scene, _uuid(scene["id"]))
        with pytest.raises(DirectContentWriteError):
            obj.content = "sneaky"


# --- R3: autosave coalescing ----------------------------------------------------------------


async def test_editor_autosaves_fold_into_one_revision(client, scene):
    assert (await _save(client, scene["id"], "Typing", 1, "tab-1")).status_code == 200
    assert (await _save(client, scene["id"], "Typing more", 2, "tab-1")).status_code == 200
    resp = await _save(client, scene["id"], "Typing more still", 3, "tab-1")
    assert resp.json()["content_revision"] == 4
    history = await _history(client, scene["id"])
    assert [i["revision"] for i in history["items"]] == [4, 1]
    latest = (await client.get(f"/api/scenes/{scene['id']}/revisions/4")).json()
    assert latest["content"] == "Typing more still"


async def test_two_editors_never_fold_into_each_other(client, scene):
    """Another tab's save, or a save over a conflict, keeps its own revision, so
    the text it replaced stays in the history."""
    assert (await _save(client, scene["id"], "Tab one", 1, "tab-1")).status_code == 200
    assert (await _save(client, scene["id"], "Tab two", 2, "tab-2")).status_code == 200
    assert (await _save(client, scene["id"], "Tab one again", 3, "tab-1")).status_code == 200
    history = await _history(client, scene["id"])
    assert [i["revision"] for i in history["items"]] == [4, 3, 2, 1]
    texts = [
        (await client.get(f"/api/scenes/{scene['id']}/revisions/{n}")).json()["content"]
        for n in (2, 3)
    ]
    assert texts == ["Tab one", "Tab two"]


async def test_saves_without_an_editor_session_never_fold(client, scene):
    assert (await _save(client, scene["id"], "API one", 1)).status_code == 200
    assert (await _save(client, scene["id"], "API two", 2)).status_code == 200
    assert (await _history(client, scene["id"]))["total"] == 3


async def test_other_sources_never_fold(client, scene, session_factory):
    assert (await _save(client, scene["id"], "Typed", 1, "tab-1")).status_code == 200
    async with session_factory() as db:
        obj = await db.get(Scene, _uuid(scene["id"]))
        await revisions.save_content(db, obj, "AI wrote this", actor_id=None, source="ai_chat")
        await db.commit()
    resp = await _save(client, scene["id"], "Typed after the AI", 3, "tab-1")
    assert resp.status_code == 200
    sources = [i["source"] for i in (await _history(client, scene["id"]))["items"]]
    assert sources == ["editor", "ai_chat", "editor", "created"]


async def test_a_pinned_revision_is_not_folded_into(client, scene):
    resp = await _save(client, scene["id"], "Sent to my editor", 1, "tab-1")
    assert resp.status_code == 200
    resp = await client.put(f"/api/scenes/{scene['id']}/revisions/2/pin", json={"pinned": True})
    assert resp.status_code == 200 and resp.json()["pinned"] is True
    assert (await _save(client, scene["id"], "Kept writing", 2, "tab-1")).status_code == 200
    history = await _history(client, scene["id"])
    assert [i["revision"] for i in history["items"]] == [3, 2, 1]


async def test_a_quiet_gap_starts_a_new_revision(client, scene, monkeypatch):
    monkeypatch.setattr(revisions, "COALESCE_WINDOW", timedelta(0))
    assert (await _save(client, scene["id"], "Monday", 1, "tab-1")).status_code == 200
    assert (await _save(client, scene["id"], "Tuesday", 2, "tab-1")).status_code == 200
    assert (await _history(client, scene["id"]))["total"] == 3


# --- R5: retention ----------------------------------------------------------------------


async def _set_account_retention(client, value):
    resp = await client.put("/api/auth/me", json={"revision_retention": value})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_account_retention_prunes_oldest_and_keeps_pins(
    client, me_client, scene, no_coalescing
):
    me = await _set_account_retention(me_client, 3)
    assert me["revision_retention"] == 3 and me["revision_retention_default"] == 50
    for n in range(1, 4):
        assert (await _save(client, scene["id"], f"v{n}", n)).status_code == 200
    await client.put(f"/api/scenes/{scene['id']}/revisions/2/pin", json={"pinned": True})
    for n in range(4, 8):
        assert (await _save(client, scene["id"], f"v{n}", n)).status_code == 200
    history = await _history(client, scene["id"])
    revs = [i["revision"] for i in history["items"]]
    # Three unpinned (the current one among them) plus the pin.
    assert revs == [8, 7, 6, 2]
    assert history["retention"] == 3


async def test_lowering_the_limit_prunes_only_on_the_next_save(
    client, me_client, scene, no_coalescing
):
    for n in range(1, 6):
        await _save(client, scene["id"], f"v{n}", n)
    await _set_account_retention(me_client, 2)
    assert (await _history(client, scene["id"]))["total"] == 6
    await _save(client, scene["id"], "v6", 6)
    assert [i["revision"] for i in (await _history(client, scene["id"]))["items"]] == [7, 6]


async def test_a_work_overrides_the_account_and_zero_keeps_everything(
    client, me_client, work, scene, no_coalescing
):
    await _set_account_retention(me_client, 2)
    resp = await client.put(f"/api/works/{work['id']}", json={"revision_retention": 0})
    assert resp.status_code == 200 and resp.json()["revision_retention"] == 0
    for n in range(1, 6):
        await _save(client, scene["id"], f"v{n}", n)
    history = await _history(client, scene["id"])
    assert history["total"] == 6 and history["retention"] == 0


async def test_null_restores_the_default(me_client):
    await _set_account_retention(me_client, 5)
    assert (await _set_account_retention(me_client, None))["revision_retention"] is None
    # Omitting the field leaves it alone.
    await _set_account_retention(me_client, 7)
    resp = await me_client.put("/api/auth/me", json={"display_name": "Someone"})
    assert resp.json()["revision_retention"] == 7


@pytest.mark.parametrize("value", [-1, 1001])
async def test_out_of_range_retention_is_refused(client, work, value):
    assert (await client.put("/api/auth/me", json={"revision_retention": value})).status_code == 422
    resp = await client.put(f"/api/works/{work['id']}", json={"revision_retention": value})
    assert resp.status_code == 422


# --- R6: restore never deletes history -------------------------------------------------


async def test_restore_writes_a_new_revision(client, scene, no_coalescing, session_factory):
    await _save(client, scene["id"], "Second", 1)
    await _save(client, scene["id"], "Third", 2)
    resp = await client.post(
        f"/api/scenes/{scene['id']}/revisions/1/restore", json={"expected_revision": 3}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"changed": True, "current_revision": 4, "restored_from": 1}
    current = (await client.get(f"/api/scenes/{scene['id']}")).json()
    assert current["content"] == "First draft." and current["content_revision"] == 4
    history = await _history(client, scene["id"])
    assert [i["revision"] for i in history["items"]] == [4, 3, 2, 1]
    assert history["items"][0]["source"] == "restore"
    assert history["items"][0]["restored_from"] == 1
    await _assert_history_matches_text(session_factory)


async def test_a_revision_restored_from_is_never_folded(client, scene):
    await _save(client, scene["id"], "Typed", 1, "tab-1")  # revision 2, editor
    await client.post(
        f"/api/scenes/{scene['id']}/revisions/2/restore", json={"expected_revision": 2}
    )  # same text: no change
    await client.post(
        f"/api/scenes/{scene['id']}/revisions/1/restore", json={"expected_revision": 2}
    )  # revision 3, restore
    await _save(client, scene["id"], "Typed again", 3, "tab-1")  # revision 4, new (after a restore)
    assert [i["revision"] for i in (await _history(client, scene["id"]))["items"]] == [4, 3, 2, 1]


async def test_restore_against_a_stale_view_is_refused(client, scene, no_coalescing):
    await _save(client, scene["id"], "Second", 1)
    resp = await client.post(
        f"/api/scenes/{scene['id']}/revisions/1/restore", json={"expected_revision": 1}
    )
    assert resp.status_code == 409 and resp.json()["current_revision"] == 2


async def test_unknown_revisions_are_404(client, scene):
    assert (await client.get(f"/api/scenes/{scene['id']}/revisions/99")).status_code == 404
    resp = await client.post(
        f"/api/scenes/{scene['id']}/revisions/99/restore", json={"expected_revision": 1}
    )
    assert resp.status_code == 404


async def test_history_pages_back(client, scene, no_coalescing):
    for n in range(1, 6):
        await _save(client, scene["id"], f"v{n}", n)
    first = await _history(client, scene["id"], limit=2)
    assert [i["revision"] for i in first["items"]] == [6, 5] and first["next_before"] == 5
    second = await _history(client, scene["id"], limit=2, before=5)
    assert [i["revision"] for i in second["items"]] == [4, 3]


# --- every writer records history ---------------------------------------------------------


async def test_split_records_both_halves(client, scene, session_factory):
    await _save(client, scene["id"], "Before.\n\n---\n\nAfter.", 1)
    resp = await client.post(f"/api/scenes/{scene['id']}/split")
    assert resp.status_code == 200, resp.text
    first, second = resp.json()
    assert first["content"] == "Before." and second["content"] == "After."
    assert (await _history(client, first["id"]))["items"][0]["source"] == "split"
    new = await _history(client, second["id"])
    assert new["total"] == 1 and new["items"][0]["source"] == "split"
    await _assert_history_matches_text(session_factory)


async def test_comment_apply_and_revert_are_revisions(client, scene, session_factory):
    await _save(client, scene["id"], "The door was open.", 1)
    comment = (
        await client.post(
            f"/api/scenes/{scene['id']}/comments",
            json={"anchor_text": "open", "content": "Shut it", "suggestion": "shut"},
        )
    ).json()
    resp = await client.post(f"/api/comments/{comment['id']}/apply")
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == "The door was shut."
    resp = await client.post(f"/api/scenes/{scene['id']}/revert")
    assert resp.status_code == 200, resp.text
    sources = [i["source"] for i in (await _history(client, scene["id"]))["items"]]
    assert sources[:2] == ["comment_revert", "comment_apply"]
    await _assert_history_matches_text(session_factory)


async def test_the_ai_assistant_writes_a_revision(session_factory, scene, test_user):
    from app.services import ai_tools

    token = ai_tools._acting_user.set(test_user.id)
    try:
        async with session_factory() as db:
            result = await ai_tools._write_scene(
                db, {"scene_id": scene["id"], "content": "Written by AI."}
            )
    finally:
        ai_tools._acting_user.reset(token)
    assert result["action"] == "updated_scene"
    async with session_factory() as db:
        rows = (
            await db.execute(
                select(SceneRevision.source, SceneRevision.actor_user_id)
                .where(SceneRevision.scene_id == _uuid(scene["id"]))
                .order_by(SceneRevision.revision.desc())
            )
        ).all()
    assert rows[0] == ("ai_chat", test_user.id)
    await _assert_history_matches_text(session_factory)


async def test_markdown_import_records_import_revisions(client, session_factory):
    resp = await client.post(
        "/api/import/paste",
        data={"content": "# Book\n\n## Chapter 1\n\nOnce upon a time.\n", "use_ai": "false"},
    )
    assert resp.status_code == 201, resp.text
    async with session_factory() as db:
        sources = (await db.execute(select(SceneRevision.source))).scalars().all()
    assert sources and set(sources) == {"import"}
    await _assert_history_matches_text(session_factory)


async def test_history_survives_the_trash_and_goes_with_a_purge(client, scene, session_factory):
    assert (await client.delete(f"/api/scenes/{scene['id']}")).status_code == 204
    async with session_factory() as db:
        kept = (await db.execute(select(SceneRevision))).scalars().all()
    assert len(kept) == 1  # in the trash, history intact
    item = (await client.get("/api/trash")).json()["items"][0]
    assert (await client.delete(f"/api/trash/{item['id']}")).status_code == 204
    async with session_factory() as db:
        left = (await db.execute(select(SceneRevision))).scalars().all()
    assert left == []


async def test_baselines_fill_in_missing_history(session_factory, scene):
    """Archives from before revision history load with none; a baseline is added."""
    async with session_factory() as db:
        await db.execute(SceneRevision.__table__.delete())
        await db.commit()
        assert await revisions.ensure_baselines(db) == 1
        await db.commit()
    await _assert_history_matches_text(session_factory)


# --- sections (D15) ---------------------------------------------------------------------


async def test_sections_have_history_too(client, work, no_coalescing):
    resp = await client.post(
        f"/api/{work['id']}/sections",
        json={"section_type": "dedication", "placement": "front_matter", "content": "For A."},
    )
    assert resp.status_code == 201, resp.text
    section = resp.json()
    assert section["content_revision"] == 1
    resp = await client.put(
        f"/api/sections/{section['id']}", json={"content": "For B.", "expected_revision": 1}
    )
    assert resp.status_code == 200 and resp.json()["content_revision"] == 2
    stale = await client.put(
        f"/api/sections/{section['id']}", json={"content": "For C.", "expected_revision": 1}
    )
    assert stale.status_code == 409
    resp = await client.post(
        f"/api/sections/{section['id']}/revisions/1/restore", json={"expected_revision": 2}
    )
    assert resp.status_code == 200 and resp.json()["current_revision"] == 3
    listing = (await client.get(f"/api/sections/{section['id']}/revisions")).json()
    assert [i["source"] for i in listing["items"]] == ["restore", "editor", "created"]
    assert (await client.get(f"/api/sections/{section['id']}")).json()["content"] == "For A."


def _uuid(value):
    import uuid

    return uuid.UUID(str(value))
