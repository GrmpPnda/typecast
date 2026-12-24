# ruff: noqa: F811  (pytest fixtures imported from test_mcp are injected by name)
"""MCP Phase 2b: review comments (docs/mcp-design.md 15.4, 15.6, 15.11).

Through the real /mcp transport with real signed tokens. A call may add
comments only when its token carries Typecast.Review *and* the author switched
comments:write on for the grant. Comments never change the prose; anchors are
exact; every batch is all or none; retries with the same idempotency key are
no-ops. CI also runs this file against PostgreSQL.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from sqlalchemy import select

from app.models.comment import Comment
from app.models.integration_grant import IntegrationGrant
from app.models.mcp_receipt import McpReceipt
from app.models.scene import Scene
from app.services.revisions import save_content, set_locked
from tests.test_mcp import (  # noqa: F401  (fixtures are used by name)
    fake_tenant_keys,
    library,
    mcp_app,
    mcp_client,
    rpc,
    token,
)
from tests.test_mcp_library import books, tool  # noqa: F401

REVIEWER_ROLES = ["Typecast.Read", "Typecast.Review"]


async def _allow_comments(session_factory, library, on=True):
    async with session_factory() as db:
        grant = await db.get(IntegrationGrant, library["grants"]["alice"].id)
        scopes = set(grant.scopes)
        (scopes.add if on else scopes.discard)("comments:write")
        grant.scopes = sorted(scopes)
        await db.commit()


def _reviewer(library):
    return token(library["subjects"]["alice"], roles=REVIEWER_ROLES)


async def _comments(session_factory, scene_id):
    async with session_factory() as db:
        return (
            await db.execute(
                select(Comment).where(Comment.scene_id == scene_id).order_by(Comment.anchor_from)
            )
        ).scalars().all()


async def _revision(session_factory, scene_id):
    async with session_factory() as db:
        return (await db.get(Scene, scene_id)).content_revision


async def _add(client, bearer, scene, revision, key, comments):
    return await tool(
        client, bearer, "add_comments", scene_id=str(scene.id), expected_revision=revision,
        idempotency_key=key, comments=comments,
    )


# --- permissions --------------------------------------------------------------------------


async def test_comments_need_both_the_role_and_the_authors_switch(
    mcp_client, books, library, session_factory
):
    s1 = books["s1"]
    ask = [{"anchor_text": "Ada Wren", "content": "Who is she to the narrator?"}]
    # Role but no switch.
    got = await _add(mcp_client, _reviewer(library), s1, 1, "key-role-only", ask)
    assert got["error"]["code"] == "FORBIDDEN"
    # Switch but no role (the read-only relay's token).
    await _allow_comments(session_factory, library)
    got = await _add(mcp_client, books["alice"], s1, 1, "key-switch-only", ask)
    assert got["error"]["code"] == "FORBIDDEN"
    assert await _comments(session_factory, s1.id) == []
    # Both.
    got = await _add(mcp_client, _reviewer(library), s1, 1, "key-both-00", ask)
    assert got["count"] == 1, got


async def test_tools_list_marks_add_comments_as_a_non_destructive_write(mcp_client, library):
    resp = await rpc(mcp_client, "tools/list", bearer=_reviewer(library))
    tools = {t["name"]: t for t in resp.json()["result"]["tools"]}
    hints = tools["add_comments"]["annotations"]
    assert hints["readOnlyHint"] is False and hints["destructiveHint"] is False
    assert hints["idempotentHint"] is True


# --- the comments ---------------------------------------------------------------------------


async def test_comments_are_stored_exactly_and_the_prose_is_untouched(
    mcp_client, books, library, session_factory
):
    await _allow_comments(session_factory, library)
    s2 = books["s2"]
    before = s2.content
    got = await _add(mcp_client, _reviewer(library), s2, 1, "batch-0001", [
        {"anchor_text": "Tobias rowed.", "content": "Show the effort.",
         "suggestion": "Tobias leaned on the oars."},
        {"anchor_text": "🦊 fox", "content": "Keep the emoji?"},
    ])
    assert got["count"] == 2 and got["revision"] == 1 and got["replayed"] is False
    rows = [c for c in await _comments(session_factory, s2.id) if c.source == "mcp"]
    assert [(c.author, c.anchor_revision) for c in rows] == [("alice", 1)] * 2
    assert all(c.grant_id == library["grants"]["alice"].id for c in rows)
    for c in rows:  # code-point offsets into the exact Markdown
        assert before[c.anchor_from:c.anchor_to] == c.anchor_text
    async with session_factory() as db:
        scene = await db.get(Scene, s2.id)
    assert scene.content == before and scene.content_revision == 1

    listing = await tool(mcp_client, books["alice"], "list_comments", scene_id=str(s2.id))
    mine = [i for i in listing["items"] if i["source"] == "mcp"]
    assert len(mine) == 2 and {i["anchor_revision"] for i in mine} == {1}


async def test_a_stale_revision_is_refused_and_nothing_is_stored(
    mcp_client, books, library, session_factory
):
    await _allow_comments(session_factory, library)
    s1 = books["s1"]
    async with session_factory() as db:
        await save_content(db, await db.get(Scene, s1.id), s1.content + " More.", actor_id=None,
                           source="editor")
        await db.commit()
    got = await _add(mcp_client, _reviewer(library), s1, 1, "stale-0001",
                     [{"anchor_text": "Ada Wren", "content": "x"}])
    assert got["error"]["code"] == "REVISION_CONFLICT"
    assert got["error"]["current_revision"] == 2
    assert await _comments(session_factory, s1.id) == []


async def test_a_batch_is_all_or_none(mcp_client, books, library, session_factory):
    await _allow_comments(session_factory, library)
    s1 = books["s1"]
    got = await _add(mcp_client, _reviewer(library), s1, 1, "allnone-01", [
        {"anchor_text": "Ada Wren", "content": "fine"},
        {"anchor_text": "not in the scene", "content": "bad"},
    ])
    assert got["error"]["code"] == "ANCHOR_NOT_FOUND" and got["error"]["comment_index"] == 1
    assert await _comments(session_factory, s1.id) == []


async def test_anchors_must_be_unique_or_pinned(mcp_client, books, library, session_factory):
    await _allow_comments(session_factory, library)
    s3 = books["s3"]
    async with session_factory() as db:
        await save_content(db, await db.get(Scene, s3.id), "The door. Then the door again.",
                           actor_id=None, source="editor")
        await db.commit()
    reviewer = _reviewer(library)
    ambiguous = await _add(mcp_client, reviewer, s3, 2, "ambig-0001",
                           [{"anchor_text": "door", "content": "Which?"}])
    assert ambiguous["error"]["code"] == "ANCHOR_AMBIGUOUS"
    assert ambiguous["error"]["occurrences"] == 2
    wrong = await _add(mcp_client, reviewer, s3, 2, "pinned-bad",
                       [{"anchor_text": "door", "content": "x", "anchor_from": 0, "anchor_to": 4}])
    assert wrong["error"]["code"] == "ANCHOR_NOT_FOUND"
    half = await _add(mcp_client, reviewer, s3, 2, "pinned-half",
                      [{"anchor_text": "door", "content": "x", "anchor_from": 4}])
    assert half["error"]["code"] == "INVALID_ARGUMENT"
    ok = await _add(mcp_client, reviewer, s3, 2, "pinned-good",
                    [{"anchor_text": "door", "content": "The second one.",
                      "anchor_from": 19, "anchor_to": 23}])
    assert ok["count"] == 1 and ok["comments"][0]["anchor_from"] == 19


async def test_extra_or_oversized_fields_are_refused(mcp_client, books, library, session_factory):
    await _allow_comments(session_factory, library)
    reviewer = _reviewer(library)
    extra = await _add(mcp_client, reviewer, books["s1"], 1, "extra-0001",
                       [{"anchor_text": "Ada Wren", "content": "x", "author": "The Author"}])
    assert "error" in extra  # the author label comes from the grant, never the caller
    big = await _add(mcp_client, reviewer, books["s1"], 1, "big-00001",
                     [{"anchor_text": "Ada Wren", "content": "x" * 8193}])
    assert "error" in big
    assert await _comments(session_factory, books["s1"].id) == []


async def test_comments_are_allowed_on_a_locked_scene(mcp_client, books, library, session_factory):
    """D21: comments do not change the text. Applying one stays blocked in the app."""
    await _allow_comments(session_factory, library)
    async with session_factory() as db:
        set_locked(await db.get(Scene, books["s1"].id), books["owner_id"], True)
        await db.commit()
    got = await _add(mcp_client, _reviewer(library), books["s1"], 1, "locked-001",
                     [{"anchor_text": "Ada Wren", "content": "Fine to comment."}])
    assert got["count"] == 1


async def test_another_accounts_scene_is_not_found(mcp_client, books, library, session_factory):
    await _allow_comments(session_factory, library)
    got = await _add(mcp_client, _reviewer(library), books["bob_scene"], 1, "other-0001",
                     [{"anchor_text": "Ada", "content": "x"}])
    assert got["error"]["code"] == "NOT_FOUND"
    assert await _comments(session_factory, books["bob_scene"].id) == []


# --- idempotency and budget ---------------------------------------------------------------


async def test_a_retry_with_the_same_key_is_a_no_op(mcp_client, books, library, session_factory):
    await _allow_comments(session_factory, library)
    reviewer, s1 = _reviewer(library), books["s1"]
    batch = [{"anchor_text": "Ada Wren", "content": "Who is she?"}]
    first = await _add(mcp_client, reviewer, s1, 1, "retry-0001", batch)
    again = await _add(mcp_client, reviewer, s1, 1, "retry-0001", batch)
    assert again["replayed"] is True
    assert again["comments"] == first["comments"]
    assert len(await _comments(session_factory, s1.id)) == 1

    changed = await _add(mcp_client, reviewer, s1, 1, "retry-0001",
                         [{"anchor_text": "Ada Wren", "content": "Something else."}])
    assert changed["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert len(await _comments(session_factory, s1.id)) == 1


async def test_receipts_hold_no_prose(mcp_client, books, library, session_factory):
    await _allow_comments(session_factory, library)
    await _add(mcp_client, _reviewer(library), books["s1"], 1, "receipt-01",
               [{"anchor_text": "Ada Wren", "content": "A distinctive remark."}])
    async with session_factory() as db:
        receipt = (await db.execute(select(McpReceipt))).scalar_one()
    stored = json.dumps(receipt.result)
    assert "Ada Wren" not in stored and "distinctive" not in stored
    assert receipt.payload_hash.startswith("sha256:")


async def test_writes_have_their_own_budget(mcp_client, mcp_app, books, library, session_factory):
    await _allow_comments(session_factory, library)
    mcp_app.state.mcp_server.typecast_write_limiter.per_minute = 1  # one write per hour
    reviewer = _reviewer(library)
    batch = [{"anchor_text": "Ada Wren", "content": "x"}]
    assert (await _add(mcp_client, reviewer, books["s1"], 1, "budget-001", batch))["count"] == 1
    limited = await _add(mcp_client, reviewer, books["s1"], 1, "budget-002", batch)
    assert limited["error"]["code"] == "RATE_LIMITED" and limited["error"]["retry_after_seconds"]
    # Reads are not charged to the write budget.
    read = await tool(mcp_client, reviewer, "get_scene", scene_id=str(books["s1"].id))
    assert "error" not in read


# --- the author's switch (REST) -----------------------------------------------------------


@pytest.fixture
def grant_api(mcp_app, library, session_factory):
    """Call /api/integrations as an account, through the same app and the test
    database (mcp_app does not override get_db, which would be the dev one)."""
    from httpx import ASGITransport, AsyncClient

    from app.api.deps import get_current_user
    from app.db.engine import get_db

    async def test_db():
        async with session_factory() as session:
            yield session

    mcp_app.dependency_overrides[get_db] = test_db

    def as_user(name):
        mcp_app.dependency_overrides[get_current_user] = lambda: library[name]
        return AsyncClient(transport=ASGITransport(app=mcp_app), base_url="https://typecast.test")

    yield as_user
    mcp_app.dependency_overrides.clear()


async def test_the_author_switches_comments_on_and_off(grant_api, library, session_factory):
    grant_id = library["grants"]["alice"].id
    async with grant_api("alice") as api:
        on = await api.patch(f"/api/integrations/{grant_id}", json={"comments_write": True})
        assert on.status_code == 200, on.text
        assert "comments:write" in on.json()["scopes"]
        assert "manuscript:read" in on.json()["scopes"]
        off = await api.patch(f"/api/integrations/{grant_id}", json={"comments_write": False})
        assert "comments:write" not in off.json()["scopes"]
        sneaky = await api.patch(
            f"/api/integrations/{grant_id}", json={"comments_write": True, "scopes": ["admin"]}
        )
        assert sneaky.status_code == 422
    async with grant_api("bob") as api:
        other = await api.patch(f"/api/integrations/{grant_id}", json={"comments_write": True})
        assert other.status_code == 404


async def test_re_adding_a_revoked_grant_starts_read_only(grant_api, library, session_factory):
    await _allow_comments(session_factory, library)
    grant_id = library["grants"]["alice"].id
    async with grant_api("alice") as api:
        await api.delete(f"/api/integrations/{grant_id}")
        refused = await api.patch(f"/api/integrations/{grant_id}", json={"comments_write": True})
        assert refused.status_code == 409


# --- Apply in the app is strict for MCP suggestions ---------------------------------------


async def _mcp_comment(session_factory, scene_id, anchor, start, revision, suggestion):
    async with session_factory() as db:
        comment = Comment(
            id=uuid.uuid4(), scene_id=scene_id, anchor_text=anchor, anchor_from=start,
            anchor_to=start + len(anchor), content="Suggested", suggestion=suggestion,
            author="ChatGPT", source="mcp", anchor_revision=revision,
        )
        db.add(comment)
        await db.commit()
        return comment.id


async def _scene_with(client, text):
    work = (await client.post("/api/works/", json={"title": "B", "author": "A"})).json()
    chapter = (await client.post(f"/api/{work['id']}/chapters", json={"title": "C"})).json()
    return (await client.post(f"/api/chapters/{chapter['id']}/scenes",
                              json={"content": text})).json()


async def test_apply_uses_the_stored_span_when_nothing_changed(client, session_factory):
    scene = await _scene_with(client, "The door. Then the door again.")
    cid = await _mcp_comment(session_factory, uuid.UUID(scene["id"]), "door", 19, 1, "gate")
    resp = await client.post(f"/api/comments/{cid}/apply")
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == "The door. Then the gate again."


async def test_apply_follows_a_unique_anchor_after_an_edit(client, session_factory):
    scene = await _scene_with(client, "Ada counted doors.")
    cid = await _mcp_comment(session_factory, uuid.UUID(scene["id"]), "counted", 4, 1, "tallied")
    await client.put(f"/api/scenes/{scene['id']}",
                     json={"content": "Later, Ada counted doors.", "expected_revision": 1})
    resp = await client.post(f"/api/comments/{cid}/apply")
    assert resp.status_code == 200, resp.text
    assert resp.json()["content"] == "Later, Ada tallied doors."


@pytest.mark.parametrize(("after", "reason"), [
    ("Ada tallied doors.", "no longer in the scene"),
    ("Ada counted doors and counted again.", "more than once"),
])
async def test_apply_refuses_rather_than_guess(client, session_factory, after, reason):
    scene = await _scene_with(client, "Ada counted doors.")
    cid = await _mcp_comment(session_factory, uuid.UUID(scene["id"]), "counted", 4, 1, "tallied")
    await client.put(f"/api/scenes/{scene['id']}",
                     json={"content": after, "expected_revision": 1})
    resp = await client.post(f"/api/comments/{cid}/apply")
    assert resp.status_code == 409 and reason in resp.json()["detail"]
    current = (await client.get(f"/api/scenes/{scene['id']}")).json()
    assert current["content"] == after


# --- checks made inside the write transaction (both engines) ------------------------------


async def _direct(session_factory, library, books, *, scene_key="s1", key="direct-001",
                  user="alice", text="Who is she?"):
    from app.services import review
    from app.services.library import LibraryError

    async with session_factory() as db:
        try:
            return await review.add_comments(
                db,
                user_id=library[user].id,
                grant_id=library["grants"]["alice"].id,
                scene_id=books[scene_key].id,
                expected_revision=1,
                idempotency_key=key,
                comments=[review.NewComment(anchor_text="Ada Wren", content=text)],
            )
        except LibraryError as exc:
            return {"error": {"code": exc.code, **exc.detail}}


@pytest.mark.parametrize("change", ["revoked", "switched_off", "deactivated", "expired"])
async def test_the_grant_is_rechecked_inside_the_transaction(
    books, library, session_factory, change
):
    """The token was valid when the request arrived; the grant changed since."""
    from datetime import UTC, datetime, timedelta

    from app.models.user import User

    await _allow_comments(session_factory, library)
    async with session_factory() as db:
        grant = await db.get(IntegrationGrant, library["grants"]["alice"].id)
        if change == "revoked":
            grant.revoked_at = datetime.now(UTC)
        elif change == "switched_off":
            grant.scopes = [s for s in grant.scopes if s != "comments:write"]
        elif change == "expired":
            grant.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        else:
            (await db.get(User, library["alice"].id)).is_active = False
        await db.commit()
    got = await _direct(session_factory, library, books)
    assert got["error"]["code"] == "FORBIDDEN"
    assert await _comments(session_factory, books["s1"].id) == []


async def test_a_retry_is_refused_once_the_grant_is_revoked(books, library, session_factory):
    from datetime import UTC, datetime

    await _allow_comments(session_factory, library)
    assert (await _direct(session_factory, library, books, key="revoke-k1"))["count"] == 1
    async with session_factory() as db:
        (await db.get(IntegrationGrant, library["grants"]["alice"].id)).revoked_at = (
            datetime.now(UTC)
        )
        await db.commit()
    again = await _direct(session_factory, library, books, key="revoke-k1")
    assert again["error"]["code"] == "FORBIDDEN"  # not the stored receipt


async def test_a_retry_rechecks_the_scene_before_answering(books, library, session_factory):
    """A known key named with another account's scene reveals nothing about either."""
    await _allow_comments(session_factory, library)
    assert (await _direct(session_factory, library, books, key="owned-k1"))["count"] == 1
    probe = await _direct(session_factory, library, books, key="owned-k1", scene_key="bob_scene")
    assert probe["error"]["code"] == "NOT_FOUND"


async def test_a_grant_cannot_act_for_another_account(books, library, session_factory):
    await _allow_comments(session_factory, library)
    got = await _direct(session_factory, library, books, user="bob")
    assert got["error"]["code"] == "FORBIDDEN"


# --- genuinely concurrent (PostgreSQL only) -----------------------------------------------
#
# The in-memory SQLite test engine is one shared connection, so two sessions
# cannot hold separate transactions there. CI runs this file on PostgreSQL,
# where each session is its own connection and row locks are real.

on_postgres = pytest.mark.skipif(
    not os.environ.get("TYPECAST_TEST_DATABASE_URL"),
    reason="needs PostgreSQL (TYPECAST_TEST_DATABASE_URL); SQLite test DB is one connection",
)


async def _blocked(task, seconds=0.5) -> bool:
    """True if the task is still waiting after ``seconds`` (on a lock)."""
    await asyncio.sleep(seconds)
    return not task.done()


@on_postgres
async def test_an_edit_during_apply_makes_apply_a_conflict(client, session_factory):
    scene = await _scene_with(client, "Ada counted doors.")
    scene_id = uuid.UUID(scene["id"])
    cid = await _mcp_comment(session_factory, scene_id, "counted", 4, 1, "tallied")
    async with session_factory() as author:
        # The author's save holds the scene row, uncommitted, while Apply runs.
        await save_content(author, await author.get(Scene, scene_id), "Ada counted the doors.",
                           actor_id=None, source="editor", expected_revision=1)
        apply = asyncio.create_task(client.post(f"/api/comments/{cid}/apply"))
        assert await _blocked(apply), "Apply should wait for the author's save"
        await author.commit()
    resp = await apply
    assert resp.status_code == 409 and resp.json()["code"] == "REVISION_CONFLICT"
    async with session_factory() as db:
        after = await db.get(Scene, scene_id)
        comment = await db.get(Comment, cid)
    assert after.content == "Ada counted the doors." and after.content_revision == 2
    assert comment.resolved is False and after.checkpoint is None


@on_postgres
async def test_a_revoke_during_add_comments_refuses_it(mcp_client, books, library, session_factory):
    from datetime import UTC, datetime

    await _allow_comments(session_factory, library)
    async with session_factory() as author:
        grant = await author.get(IntegrationGrant, library["grants"]["alice"].id)
        grant.revoked_at = datetime.now(UTC)
        await author.flush()  # holds the grant row, uncommitted
        batch = [{"anchor_text": "Ada Wren", "content": "x"}]
        call = asyncio.create_task(
            _add(mcp_client, _reviewer(library), books["s1"], 1, "race-rev-1", batch)
        )
        assert await _blocked(call), "the call should wait for the revoke"
        await author.commit()
    got = await call
    assert "error" in got  # refused at the token check or inside the write, never stored
    assert await _comments(session_factory, books["s1"].id) == []


@on_postgres
async def test_concurrent_calls_with_one_key_store_one_batch(
    mcp_client, books, library, session_factory
):
    await _allow_comments(session_factory, library)
    batch = [{"anchor_text": "Ada Wren", "content": "Once only."}]
    results = await asyncio.gather(*[
        _add(mcp_client, _reviewer(library), books["s1"], 1, "race-key-1", batch)
        for _ in range(4)
    ])
    assert all("error" not in r for r in results), results
    assert len({json.dumps(r["comments"]) for r in results}) == 1
    assert sorted(r["replayed"] for r in results) == [False, True, True, True]
    assert len(await _comments(session_factory, books["s1"].id)) == 1
    async with session_factory() as db:
        assert len((await db.execute(select(McpReceipt))).scalars().all()) == 1
