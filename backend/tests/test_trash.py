"""The trash (docs/scene-history.md, part 4)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest_asyncio
from sqlalchemy import select

from app.models.chapter import Chapter
from app.models.comment import Comment
from app.models.revision import SceneRevision
from app.models.scene import Scene
from app.models.trash import TrashItem
from app.models.work import Work
from app.services import trash


@pytest_asyncio.fixture
async def book(client):
    work = (await client.post("/api/works/", json={"title": "Book", "author": "A"})).json()
    one = (await client.post(f"/api/{work['id']}/chapters", json={"title": "One"})).json()
    two = (await client.post(f"/api/{work['id']}/chapters", json={"title": "Two"})).json()
    scenes = []
    for n, text in enumerate(["First scene.", "Second scene.", "Third scene."]):
        scenes.append((await client.post(
            f"/api/chapters/{one['id']}/scenes", json={"content": text, "sort_order": n}
        )).json())
    section = (await client.post(f"/api/{work['id']}/sections", json={
        "section_type": "dedication", "placement": "front_matter", "content": "For A.",
    })).json()
    return {"work": work, "one": one, "two": two, "scenes": scenes, "section": section}


async def _items(client):
    resp = await client.get("/api/trash")
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


async def _scene_texts(client, chapter_id):
    return [s["content"] for s in (await client.get(f"/api/chapters/{chapter_id}/scenes")).json()]


# --- deleting moves to the trash, and the item disappears everywhere -----------------------


async def test_a_deleted_scene_is_in_the_trash_and_gone_from_the_book(client, book):
    first, second, _third = book["scenes"]
    assert (await client.delete(f"/api/scenes/{second['id']}")).status_code == 204

    assert await _scene_texts(client, book["one"]["id"]) == ["First scene.", "Third scene."]
    assert (await client.get(f"/api/scenes/{second['id']}")).status_code == 404
    assert (await client.put(f"/api/scenes/{second['id']}", json={"title": "x"})).status_code == 404
    assert (await client.get(f"/api/scenes/{second['id']}/revisions")).status_code == 404

    [item] = await _items(client)
    assert item["kind"] == "scene" and item["target_id"] == second["id"]
    assert item["work_title"] == "Book" and item["detail"]["chapter_title"] == "One"
    assert item["detail"]["words"] == 2 and item["inside_trashed_work"] is False
    purge_after = datetime.fromisoformat(item["purge_after"].replace("Z", "+00:00"))
    deleted_at = datetime.fromisoformat(item["deleted_at"].replace("Z", "+00:00"))
    assert timedelta(days=29) < purge_after - deleted_at <= timedelta(days=30)


async def test_trashed_text_is_left_out_of_exports(client, book):
    await client.delete(f"/api/scenes/{book['scenes'][1]['id']}")
    work_id = book["work"]["id"]
    resp = await client.get(f"/api/works/{work_id}/export", params={"format": "markdown"})
    assert resp.status_code == 200, resp.text
    body = resp.text
    assert "First scene." in body and "Second scene." not in body


async def test_a_deleted_chapter_takes_its_scenes(client, book):
    assert (await client.delete(f"/api/chapters/{book['one']['id']}")).status_code == 204
    chapters = (await client.get(f"/api/{book['work']['id']}/chapters")).json()
    assert [c["title"] for c in chapters] == ["Two"]
    for scene in book["scenes"]:
        assert (await client.get(f"/api/scenes/{scene['id']}")).status_code == 404
    [item] = await _items(client)
    assert item["kind"] == "chapter" and item["detail"]["scenes"] == 3


async def test_a_deleted_work_leaves_the_library(client, book):
    assert (await client.delete(f"/api/works/{book['work']['id']}")).status_code == 204
    assert book["work"]["id"] not in [w["id"] for w in (await client.get("/api/works/")).json()]
    assert (await client.get(f"/api/works/{book['work']['id']}")).status_code == 404
    assert (await client.get(f"/api/scenes/{book['scenes'][0]['id']}")).status_code == 404
    [item] = await _items(client)
    assert item["kind"] == "work" and item["detail"]["chapters"] == 2


async def test_locked_things_still_cannot_be_deleted(client, book):
    await client.post(f"/api/scenes/{book['scenes'][0]['id']}/lock")
    assert (await client.delete(f"/api/scenes/{book['scenes'][0]['id']}")).status_code == 423
    assert (await client.delete(f"/api/chapters/{book['one']['id']}")).status_code == 423
    assert (await client.delete(f"/api/works/{book['work']['id']}")).status_code == 423
    assert await _items(client) == []


# --- restoring ------------------------------------------------------------------------------


async def test_a_restored_scene_returns_to_its_place_with_its_history(client, book):
    second = book["scenes"][1]
    await client.put(f"/api/scenes/{second['id']}",
                     json={"content": "Second, revised.", "expected_revision": 1})
    await client.delete(f"/api/scenes/{second['id']}")
    [item] = await _items(client)
    resp = await client.post(f"/api/trash/{item['id']}/restore")
    assert resp.status_code == 200, resp.text
    assert await _scene_texts(client, book["one"]["id"]) == [
        "First scene.", "Second, revised.", "Third scene."
    ]
    history = (await client.get(f"/api/scenes/{second['id']}/revisions")).json()
    assert history["total"] == 2
    assert await _items(client) == []


async def test_restoring_into_a_taken_position_moves_later_scenes_down(client, book):
    first = book["scenes"][0]
    await client.delete(f"/api/scenes/{first['id']}")
    await client.post(f"/api/chapters/{book['one']['id']}/scenes",
                      json={"content": "New opening.", "sort_order": 0})
    [item] = await _items(client)
    await client.post(f"/api/trash/{item['id']}/restore")
    listed = (await client.get(f"/api/chapters/{book['one']['id']}/scenes")).json()
    assert [s["content"] for s in listed] == [
        "First scene.", "New opening.", "Second scene.", "Third scene."
    ]
    # Distinct positions, so the order does not depend on how a database breaks ties.
    assert len({s["sort_order"] for s in listed}) == 4


async def test_a_chapter_restore_brings_back_only_what_it_took(client, book):
    first = book["scenes"][0]
    await client.delete(f"/api/scenes/{first['id']}")          # trashed on its own
    await client.delete(f"/api/chapters/{book['one']['id']}")  # then the chapter
    items = {i["kind"]: i for i in await _items(client)}
    resp = await client.post(f"/api/trash/{items['chapter']['id']}/restore")
    assert resp.status_code == 200
    assert await _scene_texts(client, book["one"]["id"]) == ["Second scene.", "Third scene."]
    assert [i["kind"] for i in await _items(client)] == ["scene"]


async def test_a_scene_waits_for_its_chapter(client, book):
    first = book["scenes"][0]
    await client.delete(f"/api/scenes/{first['id']}")
    await client.delete(f"/api/chapters/{book['one']['id']}")
    scene_item = next(i for i in await _items(client) if i["kind"] == "scene")
    resp = await client.post(f"/api/trash/{scene_item['id']}/restore")
    assert resp.status_code == 409 and "chapter first" in resp.json()["detail"]


async def test_items_in_a_trashed_work_are_marked(client, book):
    await client.delete(f"/api/scenes/{book['scenes'][0]['id']}")
    await client.delete(f"/api/works/{book['work']['id']}")
    items = {i["kind"]: i for i in await _items(client)}
    assert items["scene"]["inside_trashed_work"] is True
    resp = await client.post(f"/api/trash/{items['scene']['id']}/restore")
    assert resp.status_code == 409 and "work first" in resp.json()["detail"]
    assert (await client.post(f"/api/trash/{items['work']['id']}/restore")).status_code == 200
    assert await _scene_texts(client, book["one"]["id"]) == ["Second scene.", "Third scene."]


async def test_restoring_into_a_locked_chapter_is_refused(client, book):
    await client.delete(f"/api/scenes/{book['scenes'][0]['id']}")
    await client.post(f"/api/chapters/{book['one']['id']}/lock")
    [item] = await _items(client)
    resp = await client.post(f"/api/trash/{item['id']}/restore")
    assert resp.status_code == 423
    assert [i["id"] for i in await _items(client)] == [item["id"]]


async def test_sections_go_to_the_trash_too(client, book):
    section = book["section"]
    assert (await client.delete(f"/api/sections/{section['id']}")).status_code == 204
    assert (await client.get(f"/api/sections/{section['id']}")).status_code == 404
    [item] = await _items(client)
    assert (await client.post(f"/api/trash/{item['id']}/restore")).status_code == 200
    assert (await client.get(f"/api/sections/{section['id']}")).json()["content"] == "For A."


# --- purging --------------------------------------------------------------------------------


async def test_delete_forever_takes_history_and_comments(client, book, session_factory):
    second = book["scenes"][1]
    await client.post(f"/api/scenes/{second['id']}/comments",
                      json={"anchor_text": "Second", "content": "Hm"})
    await client.delete(f"/api/scenes/{second['id']}")
    [item] = await _items(client)
    assert (await client.delete(f"/api/trash/{item['id']}")).status_code == 204
    async with session_factory() as db:
        assert await db.get(Scene, uuid.UUID(second["id"])) is None
        scene_id = uuid.UUID(second["id"])
        stmt = select(Scene).where(Scene.id == scene_id).execution_options(include_deleted=True)
        assert (await db.execute(stmt)).first() is None
        assert (await db.execute(
            select(SceneRevision).where(SceneRevision.scene_id == scene_id)
        )).first() is None
        comments = await db.execute(select(Comment).where(Comment.scene_id == scene_id))
        assert comments.first() is None
    assert await _items(client) == []


async def test_expired_items_are_purged(client, book, session_factory):
    await client.delete(f"/api/scenes/{book['scenes'][0]['id']}")
    async with session_factory() as db:
        item = (await db.execute(select(TrashItem))).scalar_one()
        item.purge_after = datetime.now(UTC) - timedelta(seconds=1)
        await db.commit()
    assert await _items(client) == []  # listing purges first
    async with session_factory() as db:
        stmt = select(Scene).execution_options(include_deleted=True)
        assert len((await db.execute(stmt)).scalars().all()) == 2


async def test_purge_expired_runs_for_everyone(book, client, session_factory):
    await client.delete(f"/api/works/{book['work']['id']}")
    async with session_factory() as db:
        (await db.execute(select(TrashItem))).scalar_one().purge_after = (
            datetime.now(UTC) - timedelta(seconds=1)
        )
        await db.commit()
        assert await trash.purge_expired(db) == 1
        stmt = select(Work).execution_options(include_deleted=True)
        assert (await db.execute(stmt)).scalars().all() == []


async def test_empty_trash(client, book, session_factory):
    await client.delete(f"/api/scenes/{book['scenes'][0]['id']}")
    await client.delete(f"/api/chapters/{book['two']['id']}")
    await client.delete(f"/api/works/{book['work']['id']}")
    assert (await client.delete("/api/trash")).status_code == 204
    assert await _items(client) == []
    async with session_factory() as db:
        for model in (Work, Chapter, Scene):
            stmt = select(model).execution_options(include_deleted=True)
            assert (await db.execute(stmt)).scalars().all() == []


# --- nobody else sees it ----------------------------------------------------------------------


async def test_the_trash_is_left_out_of_backups_as_trash(client, book, session_factory):
    """Backups read every row, trashed or not, so a restore brings the trash back."""
    from app.services import portable

    await client.delete(f"/api/scenes/{book['scenes'][0]['id']}")
    async with session_factory() as db:
        conn = await db.connection()
        rows = await portable.export_rows(conn)
    assert len(rows["scenes"]) == 3 and len(rows["trash_items"]) == 1
    assert sum(1 for r in rows["scenes"] if r["deleted_at"]) == 1
