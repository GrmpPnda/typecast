"""Locking scenes, chapters, and works (docs/scene-history.md, R10 to R14)."""

from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

from app.models.scene import Scene
from app.services import revisions

BACKEND = Path(__file__).resolve().parents[1]


@pytest_asyncio.fixture
async def book(client):
    work = (await client.post("/api/works/", json={"title": "Book", "author": "A"})).json()
    chapter = (await client.post(f"/api/{work['id']}/chapters", json={"title": "One"})).json()
    other = (await client.post(f"/api/{work['id']}/chapters", json={"title": "Two"})).json()
    scene = (
        await client.post(
            f"/api/chapters/{chapter['id']}/scenes",
            json={"content": "The door was open.\n\n---\n\nLater."},
        )
    ).json()
    sibling = (
        await client.post(
            f"/api/chapters/{chapter['id']}/scenes", json={"content": "Next.", "sort_order": 1}
        )
    ).json()
    section = (
        await client.post(
            f"/api/{work['id']}/sections",
            json={"section_type": "dedication", "placement": "front_matter", "content": "For A."},
        )
    ).json()
    comment = (
        await client.post(
            f"/api/scenes/{scene['id']}/comments",
            json={"anchor_text": "open", "content": "Shut it", "suggestion": "shut"},
        )
    ).json()
    return {
        "work": work, "chapter": chapter, "other": other, "scene": scene,
        "sibling": sibling, "section": section, "comment": comment,
    }


async def _lock(client, kind, ident):
    path = {"work": f"/api/works/{ident}", "chapter": f"/api/chapters/{ident}",
            "scene": f"/api/scenes/{ident}"}[kind]
    resp = await client.post(f"{path}/lock")
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _unlock(client, kind, ident):
    path = {"work": f"/api/works/{ident}", "chapter": f"/api/chapters/{ident}",
            "scene": f"/api/scenes/{ident}"}[kind]
    resp = await client.delete(f"{path}/lock")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _locked(resp, level):
    assert resp.status_code == 423, resp.text
    body = resp.json()
    assert body["code"] == "CONTENT_LOCKED" and body["lock_level"] == level
    assert "Unlock" in body["detail"]


async def _scene(client, scene_id):
    return (await client.get(f"/api/scenes/{scene_id}")).json()


# --- R11: what a scene lock blocks -----------------------------------------------------


async def test_a_locked_scene_refuses_every_text_change(client, book):
    scene_id = book["scene"]["id"]
    locked = await _lock(client, "scene", scene_id)
    assert locked["locked_at"] and locked["lock_level"] == "scene"

    _locked(await client.put(f"/api/scenes/{scene_id}",
                             json={"content": "Changed", "expected_revision": 1}), "scene")
    _locked(await client.put(f"/api/scenes/{scene_id}", json={"content": "Changed"}), "scene")
    _locked(await client.post(f"/api/scenes/{scene_id}/split"), "scene")
    _locked(await client.delete(f"/api/scenes/{scene_id}"), "scene")
    _locked(await client.post(f"/api/scenes/{scene_id}/revisions/1/restore",
                              json={"expected_revision": 1}), "scene")
    _locked(await client.post(f"/api/comments/{book['comment']['id']}/apply"), "scene")
    _locked(await client.post(f"/api/scenes/{scene_id}/rewrite"), "scene")
    _locked(await client.put(f"/api/scenes/{scene_id}", json={"sort_order": 5}), "scene")

    after = await _scene(client, scene_id)
    assert after["content"] == book["scene"]["content"] and after["content_revision"] == 1


async def test_a_locked_scene_keeps_its_metadata_and_comments_editable(client, book):
    scene_id = book["scene"]["id"]
    await _lock(client, "scene", scene_id)
    resp = await client.put(
        f"/api/scenes/{scene_id}", json={"title": "Night", "notes": "n", "status": "final"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "Night" and resp.json()["status"] == "final"
    resp = await client.post(
        f"/api/scenes/{scene_id}/comments", json={"anchor_text": "door", "content": "Which?"}
    )
    assert resp.status_code == 201
    # Saving identical text changes nothing, so nothing is refused.
    resp = await client.put(f"/api/scenes/{scene_id}", json={"content": book["scene"]["content"]})
    assert resp.status_code == 200


async def test_unlocking_restores_editing(client, book):
    scene_id = book["scene"]["id"]
    await _lock(client, "scene", scene_id)
    unlocked = await _unlock(client, "scene", scene_id)
    assert unlocked["locked_at"] is None and unlocked["lock_level"] is None
    resp = await client.put(f"/api/scenes/{scene_id}",
                            json={"content": "Changed", "expected_revision": 1})
    assert resp.status_code == 200


async def test_locking_twice_keeps_the_original_time(client, book):
    first = await _lock(client, "scene", book["scene"]["id"])
    second = await _lock(client, "scene", book["scene"]["id"])
    assert first["locked_at"] == second["locked_at"]


async def test_a_lock_is_checked_inside_the_write(session_factory, client, book):
    """A lock set after the writer loaded the scene still stops the write."""
    scene_id = uuid.UUID(book["scene"]["id"])
    async with session_factory() as writer:
        scene = await writer.get(Scene, scene_id)
        await _lock(client, "chapter", book["chapter"]["id"])
        with pytest.raises(revisions.ContentLockedError) as exc:
            await revisions.save_content(writer, scene, "Too late", actor_id=None,
                                         source="editor", expected_revision=1)
        assert exc.value.level == "chapter"


# --- chapter and work locks reach everything inside -----------------------------------


async def test_a_chapter_lock_covers_its_scenes(client, book):
    chapter_id = book["chapter"]["id"]
    locked = await _lock(client, "chapter", chapter_id)
    assert locked["lock_level"] == "chapter"
    assert (await _scene(client, book["scene"]["id"]))["lock_level"] == "chapter"
    listing = (await client.get(f"/api/chapters/{chapter_id}/scenes")).json()
    assert {s["lock_level"] for s in listing} == {"chapter"}

    _locked(await client.put(f"/api/scenes/{book['sibling']['id']}",
                             json={"content": "x", "expected_revision": 1}), "chapter")
    _locked(await client.post(f"/api/chapters/{chapter_id}/scenes", json={"content": "x"}),
            "chapter")
    _locked(await client.delete(f"/api/chapters/{chapter_id}"), "chapter")
    _locked(await client.put(f"/api/chapters/{chapter_id}", json={"sort_order": 9}), "chapter")
    # The scene's own unlock does not lift the chapter's lock.
    await _unlock(client, "scene", book["scene"]["id"])
    assert (await _scene(client, book["scene"]["id"]))["lock_level"] == "chapter"
    # Renaming is metadata.
    resp = await client.put(f"/api/chapters/{chapter_id}", json={"title": "Renamed"})
    assert resp.status_code == 200 and resp.json()["title"] == "Renamed"


async def test_a_locked_scene_protects_its_chapter_from_deletion(client, book):
    await _lock(client, "scene", book["scene"]["id"])
    _locked(await client.delete(f"/api/chapters/{book['chapter']['id']}"), "scene")


async def test_a_work_lock_covers_everything_in_it(client, book):
    work_id = book["work"]["id"]
    locked = await _lock(client, "work", work_id)
    assert locked["locked_at"]
    assert (await _scene(client, book["scene"]["id"]))["lock_level"] == "work"
    chapters = (await client.get(f"/api/{work_id}/chapters")).json()
    assert {c["lock_level"] for c in chapters} == {"work"}
    sections = (await client.get(f"/api/{work_id}/sections")).json()
    assert {s["lock_level"] for s in sections} == {"work"}

    _locked(await client.post(f"/api/{work_id}/chapters", json={"title": "Three"}), "work")
    _locked(await client.put(f"/api/{work_id}/chapters/reorder", json={"chapters": [
        {"id": book["chapter"]["id"], "sort_order": 1},
        {"id": book["other"]["id"], "sort_order": 0},
    ]}), "work")
    _locked(await client.put(f"/api/scenes/{book['scene']['id']}",
                             json={"content": "x", "expected_revision": 1}), "work")
    section_id = book["section"]["id"]
    _locked(await client.put(f"/api/sections/{section_id}",
                             json={"content": "For B.", "expected_revision": 1}), "work")
    _locked(await client.post(f"/api/sections/{section_id}/revisions/1/restore",
                              json={"expected_revision": 1}), "work")
    _locked(await client.delete(f"/api/sections/{section_id}"), "work")
    _locked(await client.post(f"/api/{work_id}/sections", json={
        "section_type": "epigraph", "placement": "front_matter"}), "work")
    _locked(await client.delete(f"/api/works/{work_id}"), "work")

    # Metadata stays editable (D20).
    resp = await client.put(f"/api/works/{work_id}", json={"status": "published"})
    assert resp.status_code == 200 and resp.json()["status"] == "published"
    resp = await client.put(f"/api/sections/{section_id}", json={"title": "Dedication"})
    assert resp.status_code == 200


async def test_a_lock_inside_a_work_protects_the_work_from_deletion(client, book):
    await _lock(client, "scene", book["scene"]["id"])
    _locked(await client.delete(f"/api/works/{book['work']['id']}"), "scene")
    await _unlock(client, "scene", book["scene"]["id"])
    await _lock(client, "chapter", book["other"]["id"])
    _locked(await client.delete(f"/api/works/{book['work']['id']}"), "chapter")


async def test_a_locked_chapter_cannot_be_moved_but_others_can(client, book):
    await _lock(client, "chapter", book["chapter"]["id"])
    work_id = book["work"]["id"]
    _locked(await client.put(f"/api/{work_id}/chapters/reorder", json={"chapters": [
        {"id": book["chapter"]["id"], "sort_order": 5},
    ]}), "chapter")
    resp = await client.put(f"/api/{work_id}/chapters/reorder", json={"chapters": [
        {"id": book["other"]["id"], "sort_order": 7},
    ]})
    assert resp.status_code == 200


async def test_status_does_not_lock_automatically(client, book):
    """D20: marking work published or a scene final offers a lock; it never applies one."""
    await client.put(f"/api/works/{book['work']['id']}", json={"status": "published"})
    await client.put(f"/api/scenes/{book['scene']['id']}", json={"status": "final"})
    scene = await _scene(client, book["scene"]["id"])
    assert scene["lock_level"] is None


# --- the built-in AI respects locks ---------------------------------------------------


async def test_the_ai_assistant_cannot_change_locked_text(session_factory, client, book, test_user):
    from app.services import ai_tools

    await _lock(client, "work", book["work"]["id"])
    token = ai_tools._acting_user.set(test_user.id)
    try:
        async with session_factory() as db:
            wrote = await ai_tools._write_scene(
                db, {"scene_id": book["scene"]["id"], "content": "AI text"}
            )
            made = await ai_tools._create_chapter(
                db, {"work_id": book["work"]["id"], "title": "AI chapter"}
            )
    finally:
        ai_tools._acting_user.reset(token)
    assert "locked" in wrote["error"] and "locked" in made["error"]
    assert (await _scene(client, book["scene"]["id"]))["content"] == book["scene"]["content"]


# --- R13: MCP can never lock, unlock, or write ---------------------------------------


def test_no_mcp_tool_can_lock_or_unlock():
    catalog = json.loads((BACKEND.parent / "docs" / "mcp-tools-v1.json").read_text())
    tools = catalog["tools"] if isinstance(catalog, dict) else catalog
    names = {t["name"] for t in tools}
    assert not {n for n in names if "lock" in n}, names


def test_the_mcp_server_never_touches_locks():
    for path in (BACKEND / "app" / "mcp_server").glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in {"set_locked", "locked_at", "locked_by"}, (
                    f"{path.name} refers to {node.attr}; MCP must never change a lock"
                )
            if isinstance(node, ast.Name):
                assert node.id != "set_locked", path.name
