# ruff: noqa: F811  (pytest fixtures imported from test_mcp are injected by name)
"""Phase 1 MCP tools: read-only library access (docs/mcp-design.md 13.2 to 13.7).

Runs through the real /mcp transport with real signed tokens (fixtures from
test_mcp.py). CI also runs this file against PostgreSQL
(TYPECAST_TEST_DATABASE_URL), so ordering, filtering, and search must agree on
both engines. All text is synthetic.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

from app.models.chapter import Chapter
from app.models.codex import CodexEntry, EntryType
from app.models.codex_association import CodexAssociation
from app.models.comment import Comment
from app.models.integration_grant import IntegrationGrant
from app.models.scene import Scene
from app.models.section import Section, SectionPlacement, SectionType
from app.models.series import Series
from app.models.work import Work
from app.services.library import content_hash
from tests.test_mcp import (  # noqa: F401  (fixtures are used by name)
    BOB_CLIENT,
    fake_tenant_keys,
    library,
    mcp_app,
    mcp_client,
    rpc,
    token,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG = REPO_ROOT / "docs" / "mcp-tools-v1.json"

TRICKY = 'He said "50% off_now" and left.\r\nNext line: Straße, café, 🦊 fox.\n\\done'
SERIES_RULES = "Third person, past tense.\nNo em-dashes. 🧭"
WORK_RULES = "Keep the ferry scenes short."


@pytest_asyncio.fixture
async def books(session_factory, library):
    """Alice's series with one work, two chapters, three scenes, a prologue, Codex, and
    comments; Bob's work repeats some of the same words, to prove isolation."""
    alice, bob = library["alice"], library["bob"]
    series = Series(
        id=uuid.uuid4(), title="Saltmarsh", user_id=alice.id, ai_instructions=SERIES_RULES
    )
    work = Work(
        id=uuid.uuid4(),
        title="The Tide Clock",
        author="A",
        user_id=alice.id,
        series_id=series.id,
        ai_instructions=WORK_RULES,
    )
    c1 = Chapter(
        id=uuid.uuid4(),
        work_id=work.id,
        title="One",
        number=1,
        sort_order=0,
        synopsis="Ada counts doors.",
    )
    c2 = Chapter(
        id=uuid.uuid4(),
        work_id=work.id,
        title="Two",
        number=2,
        sort_order=1,
        synopsis="The stranger arrives.",
    )
    s1 = Scene(
        id=uuid.uuid4(),
        chapter_id=c1.id,
        sort_order=0,
        title="Flood",
        content="The water came up. Ada Wren counted doors.",
        word_count=7,
    )
    s2 = Scene(
        id=uuid.uuid4(),
        chapter_id=c1.id,
        sort_order=1,
        title="Ferry",
        content=TRICKY + " Tobias rowed. Ada Wren watched.",
        word_count=12,
    )
    s3 = Scene(
        id=uuid.uuid4(),
        chapter_id=c2.id,
        sort_order=0,
        title="Stranger",
        content="A woman in a grey coat stepped off the ferry.",
        word_count=10,
    )
    prologue = Section(
        id=uuid.uuid4(),
        work_id=work.id,
        section_type=SectionType.PROLOGUE,
        placement=SectionPlacement.FRONT_MATTER,
        title="Prologue",
        content="Before the storm of '31, the lamp still burned. Straße.",
    )
    ada = CodexEntry(
        id=uuid.uuid4(),
        user_id=alice.id,
        name="Ada Wren",
        entry_type=EntryType.CHARACTER,
        description="Keeper's daughter.",
        content="Seventeen. Writes everything down.",
    )
    tobias = CodexEntry(
        id=uuid.uuid4(),
        user_id=alice.id,
        name="Tobias",
        entry_type=EntryType.CHARACTER,
        description="Ferryman.",
        content="Knows the channels by sound.",
    )
    loose = CodexEntry(
        id=uuid.uuid4(),
        user_id=alice.id,
        name="Loose note",
        entry_type=EntryType.CUSTOM,
        content="Unassociated.",
    )
    bob_work = Work(id=uuid.uuid4(), title="Bob's Book", author="B", user_id=bob.id)
    bob_ch = Chapter(id=uuid.uuid4(), work_id=bob_work.id, title="B1", number=1, sort_order=0)
    bob_scene = Scene(
        id=uuid.uuid4(),
        chapter_id=bob_ch.id,
        sort_order=0,
        content="Ada Wren appears in Bob's book too. Straße.",
    )
    bob_entry = CodexEntry(
        id=uuid.uuid4(),
        user_id=bob.id,
        name="Ada Wren",
        entry_type=EntryType.CHARACTER,
        content="Bob's own Ada.",
    )
    async with session_factory() as db:
        db.add_all([series, bob_work])
        await db.commit()
        db.add_all([work])
        await db.commit()
        db.add_all([c1, c2, bob_ch, prologue, ada, tobias, loose, bob_entry])
        await db.commit()
        db.add_all([s1, s2, s3, bob_scene])
        await db.commit()
        db.add_all(
            [
                CodexAssociation(
                    id=uuid.uuid4(),
                    codex_entry_id=ada.id,
                    target_type="series",
                    target_id=series.id,
                ),
                CodexAssociation(
                    id=uuid.uuid4(), codex_entry_id=tobias.id, target_type="work", target_id=work.id
                ),
                # Alice's entry pointing at Bob's work: the association must never show.
                CodexAssociation(
                    id=uuid.uuid4(),
                    codex_entry_id=tobias.id,
                    target_type="work",
                    target_id=bob_work.id,
                ),
                CodexAssociation(
                    id=uuid.uuid4(),
                    codex_entry_id=bob_entry.id,
                    target_type="work",
                    target_id=bob_work.id,
                ),
                Comment(
                    id=uuid.uuid4(),
                    scene_id=s2.id,
                    anchor_text="Tobias rowed",
                    content="Slow this down.",
                    author="user",
                    resolved=False,
                ),
                Comment(
                    id=uuid.uuid4(),
                    scene_id=s2.id,
                    anchor_text="watched",
                    content="Done already.",
                    author="user",
                    resolved=True,
                ),
            ]
        )
        await db.commit()
    return {
        "series": series,
        "work": work,
        "c1": c1,
        "c2": c2,
        "s1": s1,
        "s2": s2,
        "s3": s3,
        "prologue": prologue,
        "ada": ada,
        "tobias": tobias,
        "loose": loose,
        "bob_work": bob_work,
        "bob_scene": bob_scene,
        "bob_entry": bob_entry,
        "alice": token(library["subjects"]["alice"]),
        "bob": token(library["subjects"]["bob"], azp=BOB_CLIENT),
        "owner_id": alice.id,
    }


async def tool(client, bearer, name, **arguments):
    resp = await rpc(client, "tools/call", {"name": name, "arguments": arguments}, bearer=bearer)
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    if result["isError"]:
        text = result["content"][0]["text"]
        try:
            # The SDK prefixes "Error executing tool <name>: " to the JSON error.
            return {"error": json.loads(text[text.index("{") :])}
        except ValueError:  # an argument validation failure from the SDK itself
            return {"error": {"code": "ARGUMENT", "message": text}}
    return result["structuredContent"]


# --- isolation: another account's IDs are NOT_FOUND, and nothing leaks ----------------------

ID_CALLS = [
    ("get_work", "work_id", "work"),
    ("list_chapters", "work_id", "work"),
    ("get_chapter", "chapter_id", "c1"),
    ("get_scene", "scene_id", "s2"),
    ("get_section", "section_id", "prologue"),
    ("get_codex_entry", "entry_id", "ada"),
    ("list_comments", "scene_id", "s2"),
    ("get_editorial_context", "scene_id", "s2"),
    ("search_manuscript", "work_id", "work"),
    ("list_codex_entries", "work_id", "work"),
    ("list_codex_entries", "series_id", "series"),
    ("search_manuscript", "series_id", "series"),
    ("list_scene_revisions", "scene_id", "s2"),
    ("get_scene_revision", "scene_id", "s2"),
    ("list_section_revisions", "section_id", "prologue"),
    ("get_section_revision", "section_id", "prologue"),
]


@pytest.mark.parametrize(("name", "param", "key"), ID_CALLS)
async def test_another_accounts_ids_are_not_found(mcp_client, books, name, param, key):
    args = {param: str(books[key].id)}
    if name == "search_manuscript":
        args["query"] = "Ada"
    if name.endswith("_revision"):
        args["revision"] = 1
    got = await tool(mcp_client, books["bob"], name, **args)
    assert got.get("error", {}).get("code") == "NOT_FOUND", got
    assert "Ada Wren counted" not in json.dumps(got) and "Seventeen" not in json.dumps(got)


async def test_made_up_ids_are_not_found(mcp_client, books):
    got = await tool(mcp_client, books["alice"], "get_scene", scene_id=str(uuid.uuid4()))
    assert got["error"]["code"] == "NOT_FOUND"


# --- series, works, chapters ----------------------------------------------------------------


async def test_list_series_counts_only_own_works(mcp_client, books):
    got = await tool(mcp_client, books["alice"], "list_series")
    # The shared fixture already gives Alice "Alice's Saga" with two works.
    assert [(s["title"], s["work_count"]) for s in got["items"]] == [
        ("Alice's Saga", 2),
        ("Saltmarsh", 1),
    ]
    assert (await tool(mcp_client, books["bob"], "list_series"))["items"] == []
    assert (await tool(mcp_client, books["alice"], "list_series", query="SALT"))["total"] == 1


async def test_get_work_returns_instructions_verbatim_and_sections(mcp_client, books):
    got = await tool(mcp_client, books["alice"], "get_work", work_id=str(books["work"].id))
    assert got["series"]["title"] == "Saltmarsh"
    assert got["instructions"]["series"]["text"] == SERIES_RULES
    assert got["instructions"]["work"]["text"] == WORK_RULES
    assert got["instructions"]["work"]["content_hash"] == content_hash(WORK_RULES)
    assert [s["section_type"] for s in got["sections"]] == ["prologue"]
    assert got["chapter_count"] == 2


async def test_instructions_need_manuscript_read(mcp_client, books, session_factory, library):
    async with session_factory() as db:
        (await db.get(IntegrationGrant, library["grants"]["alice"].id)).scopes = ["library:read"]
        await db.commit()
    got = await tool(mcp_client, books["alice"], "get_work", work_id=str(books["work"].id))
    assert "instructions" not in got and got["title"] == "The Tide Clock"
    scene = await tool(mcp_client, books["alice"], "get_scene", scene_id=str(books["s1"].id))
    assert scene["error"]["code"] == "FORBIDDEN"


async def test_chapters_in_order_with_counts(mcp_client, books):
    got = await tool(mcp_client, books["alice"], "list_chapters", work_id=str(books["work"].id))
    assert [(c["title"], c["scene_count"], c["word_count"]) for c in got["items"]] == [
        ("One", 2, 19),
        ("Two", 1, 10),
    ]
    assert got["items"][0]["synopsis_is_summary"] is True


async def test_get_chapter_pages_its_scenes(mcp_client, books):
    got = await tool(
        mcp_client, books["alice"], "get_chapter", chapter_id=str(books["c1"].id), limit=1
    )
    assert [s["title"] for s in got["scenes"]["items"]] == ["Flood"]
    assert got["scenes"]["next_offset"] == 1 and got["scenes"]["total"] == 2
    assert got["scenes"]["items"][0]["content_hash"] == content_hash(books["s1"].content)


# --- exact text and chunking ----------------------------------------------------------------


async def test_scene_text_is_returned_byte_for_byte(mcp_client, books):
    got = await tool(mcp_client, books["alice"], "get_scene", scene_id=str(books["s2"].id))
    assert got["content"]["text"] == books["s2"].content  # CRLF, emoji, quotes, backslash
    assert got["content"]["total_chars"] == len(books["s2"].content)
    assert got["content"]["next_offset"] is None


async def _set_scene(session_factory, scene_id, text):
    async with session_factory() as db:
        # Scene text changes only through the revision service.
        from app.services.revisions import save_content

        await save_content(db, await db.get(Scene, scene_id), text, actor_id=None, source="editor")
        await db.commit()


async def test_long_scenes_chunk_within_the_response_cap(mcp_client, books, session_factory):
    # Quotes, backslashes, and newlines all expand when escaped; emoji are 4 bytes.
    big = '"\\\n🦊 Straße ' * 30_000
    await _set_scene(session_factory, books["s3"].id, big)
    parts, offset, digest = [], 0, None
    while True:
        args = {"scene_id": str(books["s3"].id), "offset": offset}
        if digest:
            args["expected_content_hash"] = digest
        resp = await rpc(
            mcp_client,
            "tools/call",
            {"name": "get_scene", "arguments": args},
            bearer=books["alice"],
        )
        assert len(resp.content) <= 128 * 1024, len(resp.content)
        content = resp.json()["result"]["structuredContent"]["content"]
        parts.append(content["text"])
        digest = content["content_hash"]
        if content["next_offset"] is None:
            break
        offset = content["next_offset"]
    assert "".join(parts) == big and len(parts) > 1
    assert digest == content_hash(big)


async def test_continuing_needs_the_hash_and_detects_a_change(mcp_client, books, session_factory):
    await _set_scene(session_factory, books["s3"].id, "x" * 200_000)
    first = await tool(mcp_client, books["alice"], "get_scene", scene_id=str(books["s3"].id))
    nxt, digest = first["content"]["next_offset"], first["content"]["content_hash"]
    missing = await tool(
        mcp_client, books["alice"], "get_scene", scene_id=str(books["s3"].id), offset=nxt
    )
    assert missing["error"]["code"] == "INVALID_ARGUMENT"
    await _set_scene(session_factory, books["s3"].id, "y" * 200_000)
    changed = await tool(
        mcp_client,
        books["alice"],
        "get_scene",
        scene_id=str(books["s3"].id),
        offset=nxt,
        expected_content_hash=digest,
    )
    assert changed["error"]["code"] == "CONTENT_CHANGED"
    assert changed["error"]["current_content_hash"] == content_hash("y" * 200_000)


async def test_get_section_reads_the_prologue(mcp_client, books):
    got = await tool(
        mcp_client, books["alice"], "get_section", section_id=str(books["prologue"].id)
    )
    assert got["content"]["text"] == books["prologue"].content
    assert got["editor_path"] == f"/work/{books['work'].id}/section/{books['prologue'].id}"


# --- search ---------------------------------------------------------------------------------


async def _search(client, bearer, query, **kw):
    return await tool(client, bearer, "search_manuscript", query=query, **kw)


async def test_search_folds_unicode_case_and_stays_in_the_library(mcp_client, books):
    got = await _search(mcp_client, books["alice"], "STRASSE")
    ids = sorted(m["id"] for m in got["items"])
    assert ids == sorted([str(books["s2"].id), str(books["prologue"].id)])
    assert str(books["bob_scene"].id) not in json.dumps(got)


@pytest.mark.parametrize("needle", ["50% off_now", '"50%', "\\done", "off_"])
async def test_search_is_literal(mcp_client, books, needle):
    got = await _search(mcp_client, books["alice"], needle)
    assert [m["id"] for m in got["items"]] == [str(books["s2"].id)]


async def test_search_wildcards_match_nothing_extra(mcp_client, books):
    assert (await _search(mcp_client, books["alice"], "%%"))["total"] == 0
    assert (await _search(mcp_client, books["alice"], "__"))["total"] == 0


async def test_search_offsets_count_code_points(mcp_client, books):
    got = await _search(mcp_client, books["alice"], "fox")
    match = got["items"][0]
    assert books["s2"].content[match["offset"] : match["offset"] + 3] == "fox"


async def test_search_finds_every_occurrence_in_reading_order(mcp_client, books):
    got = await _search(mcp_client, books["alice"], "ada wren")
    assert [m["id"] for m in got["items"]] == [str(books["s1"].id), str(books["s2"].id)]


async def test_search_filters_must_agree(mcp_client, books, session_factory, library):
    other = Series(id=uuid.uuid4(), title="Other", user_id=library["alice"].id)
    async with session_factory() as db:
        db.add(other)
        await db.commit()
    got = await _search(
        mcp_client, books["alice"], "Ada", work_id=str(books["work"].id), series_id=str(other.id)
    )
    assert got["error"]["code"] == "INVALID_ARGUMENT"


# --- codex and comments ---------------------------------------------------------------------


async def test_codex_for_a_work_includes_its_series_entries(mcp_client, books):
    got = await tool(
        mcp_client, books["alice"], "list_codex_entries", work_id=str(books["work"].id)
    )
    assert [e["name"] for e in got["items"]] == ["Ada Wren", "Tobias"]
    tobias = got["items"][1]
    assert tobias["associations"] == [
        {"type": "work", "id": str(books["work"].id), "title": "The Tide Clock"}
    ]  # never the association to Bob's work


async def test_all_codex_entries_and_filters(mcp_client, books):
    everything = await tool(mcp_client, books["alice"], "list_codex_entries")
    assert [e["name"] for e in everything["items"]] == ["Ada Wren", "Loose note", "Tobias"]
    custom = await tool(mcp_client, books["alice"], "list_codex_entries", entry_type="custom")
    assert [e["name"] for e in custom["items"]] == ["Loose note"]
    bad = await tool(mcp_client, books["alice"], "list_codex_entries", entry_type="dragon")
    assert bad["error"]["code"] == "INVALID_ARGUMENT"
    bobs = await tool(mcp_client, books["bob"], "list_codex_entries")
    assert [e["content"] if "content" in e else e["name"] for e in bobs["items"]] == ["Ada Wren"]
    assert "Seventeen" not in json.dumps(bobs)


async def test_get_codex_entry(mcp_client, books):
    got = await tool(mcp_client, books["alice"], "get_codex_entry", entry_id=str(books["ada"].id))
    assert got["content"]["text"] == "Seventeen. Writes everything down."
    assert got["associations"] == [
        {"type": "series", "id": str(books["series"].id), "title": "Saltmarsh"}
    ]


async def test_list_comments_filters_resolved(mcp_client, books):
    open_ = await tool(
        mcp_client, books["alice"], "list_comments", scene_id=str(books["s2"].id), resolved=False
    )
    assert [c["content"] for c in open_["items"]] == ["Slow this down."]
    both = await tool(mcp_client, books["alice"], "list_comments", scene_id=str(books["s2"].id))
    assert both["total"] == 2


# --- editorial context ----------------------------------------------------------------------


async def test_editorial_context_assembles_the_scene(mcp_client, books):
    got = await tool(
        mcp_client,
        books["alice"],
        "get_editorial_context",
        scene_id=str(books["s2"].id),
        include_codex=True,
        include_comments=True,
    )
    assert got["target"]["content"]["text"] == books["s2"].content
    assert got["instructions"]["series"]["text"] == SERIES_RULES
    assert got["instructions"]["work"]["text"] == WORK_RULES
    neighbors = got["neighbors"]["items"]
    # Crossing the chapter boundary: s1 before, s3 (chapter two) after.
    assert [(n["direction"], n["scene_id"]) for n in neighbors] == [
        ("before", str(books["s1"].id)),
        ("after", str(books["s3"].id)),
    ]
    assert [c["synopsis"] for c in got["outline"]["items"]] == [
        "Ada counts doors.",
        "The stranger arrives.",
    ]
    names = [e["name"] for e in got["codex"]["items"]]
    assert set(names) == {"Ada Wren", "Tobias"} and "Loose note" not in names
    assert [c["content"] for c in got["comments"]["items"]] == ["Slow this down."]
    kinds = {s["kind"] for s in got["provenance"]["sources"]}
    assert {"scene", "series_instructions", "work_instructions", "codex_entry"} <= kinds
    assert "Bob" not in json.dumps(got)


async def test_editorial_context_reports_what_it_left_out(
    mcp_client, books, session_factory, library
):
    async with session_factory() as db:
        grant = await db.get(IntegrationGrant, library["grants"]["alice"].id)
        grant.scopes = ["library:read", "manuscript:read"]
        await db.commit()
    got = await tool(
        mcp_client,
        books["alice"],
        "get_editorial_context",
        scene_id=str(books["s1"].id),
        include_codex=True,
        include_comments=True,
        max_context_chars=1000,
    )
    reasons = {o["section"]: o["reason"] for o in got["provenance"]["omitted"]}
    assert reasons["codex"] == "integration lacks codex:read"
    assert reasons["comments"] == "integration lacks comments:read"
    assert "codex" not in got and "comments" not in got


async def test_neighbor_count_zero_and_first_scene(mcp_client, books):
    got = await tool(
        mcp_client,
        books["alice"],
        "get_editorial_context",
        scene_id=str(books["s1"].id),
        neighbor_count=3,
    )
    assert [n["direction"] for n in got["neighbors"]["items"]] == ["after", "after"]
    none = await tool(
        mcp_client,
        books["alice"],
        "get_editorial_context",
        scene_id=str(books["s1"].id),
        neighbor_count=0,
    )
    assert "neighbors" not in none


# --- rate limit -----------------------------------------------------------------------------


async def test_rate_limit_answers_with_retry_after(mcp_client, mcp_app, books):
    mcp_app.state.mcp_server.typecast_limiter.per_minute = 3
    for _ in range(3):
        assert "error" not in await tool(mcp_client, books["alice"], "list_series")
    limited = await tool(mcp_client, books["alice"], "list_series")
    assert limited["error"]["code"] == "RATE_LIMITED"
    assert limited["error"]["retry_after_seconds"] >= 1
    # Per grant: Bob is unaffected.
    assert "error" not in await tool(mcp_client, books["bob"], "list_series")


def test_the_limiter_is_bounded_and_windowed():
    from app.mcp_server.ratelimit import GrantRateLimiter

    now = [0.0]
    limiter = GrantRateLimiter(per_minute=2, per_day=3, clock=lambda: now[0])
    assert limiter.check("g") is None and limiter.check("g") is None
    assert limiter.check("g") == 60
    now[0] = 61
    assert limiter.check("g") is None
    now[0] = 130
    assert limiter.check("g") is not None  # the day's three are used
    now[0] = 86_401
    assert limiter.check("g") is None


# --- the published contract -----------------------------------------------------------------


async def test_tool_catalog_matches_the_published_contract(mcp_client, books):
    """docs/mcp-tools-v1.json is what relays are built against: any schema change must
    be deliberate. Regenerate with TYPECAST_UPDATE_MCP_CATALOG=1."""
    import os

    resp = await rpc(mcp_client, "tools/list", bearer=books["alice"])
    tools = sorted(
        (
            {k: t[k] for k in ("name", "description", "inputSchema", "annotations") if k in t}
            for t in resp.json()["result"]["tools"]
        ),
        key=lambda t: t["name"],
    )
    catalog = {"contract_version": "1", "tools": tools}
    rendered = json.dumps(catalog, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if os.environ.get("TYPECAST_UPDATE_MCP_CATALOG") == "1":
        CATALOG.write_text(rendered)
    assert CATALOG.read_text() == rendered, "tool schemas changed; regenerate the catalog"


async def test_another_accounts_entry_on_your_work_never_appears(
    mcp_client, books, session_factory
):
    """Bob associates his entry with Alice's work. Alice's listing and context must not
    show it; its owner filter is applied twice, so removing either alone still holds."""
    async with session_factory() as db:
        db.add(
            CodexAssociation(
                id=uuid.uuid4(),
                codex_entry_id=books["bob_entry"].id,
                target_type="work",
                target_id=books["work"].id,
            )
        )
        await db.commit()
    listed = await tool(
        mcp_client, books["alice"], "list_codex_entries", work_id=str(books["work"].id)
    )
    assert str(books["bob_entry"].id) not in json.dumps(listed)
    context = await tool(
        mcp_client,
        books["alice"],
        "get_editorial_context",
        scene_id=str(books["s1"].id),
        include_codex=True,
    )
    assert "Bob's own Ada" not in json.dumps(context)


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        ("Ada Wren watched. ada wren left.", "Ada Wren", (2, "Ada Wren")),
        ("Tobias rowed. Tobias rested.", "Tobias Marsh", (2, "Tobias")),
        ("Across the marsh they went.", "Tobias Marsh", (0, "")),  # lower-case noun
        ("Marshall arrived.", "Tobias Marsh", (0, "")),  # whole words only
        ("The Spit Light was dark.", "The Spit Light", (1, "The Spit Light")),
        ("Al left.", "Al Wren", (0, "")),  # parts under three letters ignored
        ("", "Ada", (0, "")),
    ],
)
def test_codex_names_are_found_in_full_or_by_part(text, name, expected):
    from app.services.library import name_mentions

    assert name_mentions(text, name) == expected


async def test_context_finds_entries_named_by_first_name(mcp_client, books, session_factory):
    async with session_factory() as db:
        (await db.get(CodexEntry, books["tobias"].id)).name = "Tobias Marsh"
        await db.commit()
    got = await tool(
        mcp_client,
        books["alice"],
        "get_editorial_context",
        scene_id=str(books["s2"].id),
        include_codex=True,
    )
    tobias = next(e for e in got["codex"]["items"] if e["name"] == "Tobias Marsh")
    assert tobias["reason"] == "named 1 time(s) in the scene as 'Tobias'"


# --- revision history and locks (docs/scene-history.md, R7 and R13) -----------------------


async def _edit(session_factory, model, target_id, text, source="editor"):
    from app.services.revisions import save_content

    async with session_factory() as db:
        await save_content(db, await db.get(model, target_id), text, actor_id=None, source=source)
        await db.commit()


async def test_scene_revisions_are_listed_and_read_exactly(mcp_client, books, session_factory):
    s2 = books["s2"]
    original = s2.content
    await _edit(session_factory, Scene, s2.id, "Second draft.\r\n🦊", source="ai_chat")
    await _edit(session_factory, Scene, s2.id, "Third draft.")

    listing = await tool(mcp_client, books["alice"], "list_scene_revisions", scene_id=str(s2.id))
    assert listing["current_revision"] == 3 and listing["total"] == 3
    assert [(i["revision"], i["source"], i["is_current"]) for i in listing["items"]] == [
        (3, "editor", True), (2, "ai_chat", False), (1, "created", False),
    ]
    assert "actor_user_id" not in listing["items"][0]

    first = await tool(
        mcp_client, books["alice"], "get_scene_revision", scene_id=str(s2.id), revision=1
    )
    assert first["content"]["text"] == original  # byte for byte, as created
    assert first["is_current"] is False and first["current_revision"] == 3
    second = await tool(
        mcp_client, books["alice"], "get_scene_revision", scene_id=str(s2.id), revision=2
    )
    assert second["content"]["text"] == "Second draft.\r\n🦊"

    current = await tool(mcp_client, books["alice"], "get_scene", scene_id=str(s2.id))
    assert current["revision"] == 3


async def test_revision_listing_pages_back(mcp_client, books, session_factory):
    for n in range(4):
        await _edit(session_factory, Scene, books["s3"].id, f"v{n}", source="ai_chat")
    page = await tool(
        mcp_client, books["alice"], "list_scene_revisions", scene_id=str(books["s3"].id), limit=2
    )
    assert [i["revision"] for i in page["items"]] == [5, 4] and page["next_before"] == 4
    older = await tool(
        mcp_client, books["alice"], "list_scene_revisions",
        scene_id=str(books["s3"].id), limit=2, before=4,
    )
    assert [i["revision"] for i in older["items"]] == [3, 2]


async def test_a_revision_not_kept_is_not_found(mcp_client, books):
    got = await tool(
        mcp_client, books["alice"], "get_scene_revision", scene_id=str(books["s2"].id), revision=99
    )
    assert got["error"]["code"] == "NOT_FOUND"


async def test_long_revisions_chunk_with_the_hash(mcp_client, books, session_factory):
    big = '"\\\n🦊 Straße ' * 30_000
    await _edit(session_factory, Scene, books["s3"].id, big, source="ai_chat")
    await _edit(session_factory, Scene, books["s3"].id, "short now", source="ai_chat")
    parts, offset, digest = [], 0, None
    while offset is not None:
        args = {"scene_id": str(books["s3"].id), "revision": 2, "offset": offset}
        if digest:
            args["expected_content_hash"] = digest
        got = await tool(mcp_client, books["alice"], "get_scene_revision", **args)
        parts.append(got["content"]["text"])
        digest = got["content"]["content_hash"]
        offset = got["content"]["next_offset"]
    assert "".join(parts) == big and len(parts) > 1
    missing_hash = await tool(
        mcp_client, books["alice"], "get_scene_revision",
        scene_id=str(books["s3"].id), revision=2, offset=10,
    )
    assert missing_hash["error"]["code"] == "INVALID_ARGUMENT"


async def test_section_revisions(mcp_client, books, session_factory):
    prologue = books["prologue"]
    await _edit(session_factory, Section, prologue.id, "A new prologue.")
    listing = await tool(
        mcp_client, books["alice"], "list_section_revisions", section_id=str(prologue.id)
    )
    assert [i["revision"] for i in listing["items"]] == [2, 1]
    old = await tool(
        mcp_client, books["alice"], "get_section_revision",
        section_id=str(prologue.id), revision=1,
    )
    assert old["content"]["text"] == prologue.content
    current = await tool(mcp_client, books["alice"], "get_section", section_id=str(prologue.id))
    assert current["revision"] == 2


async def _set_lock(session_factory, model, target_id, user_id):
    from app.services.revisions import set_locked

    async with session_factory() as db:
        set_locked(await db.get(model, target_id), user_id, True)
        await db.commit()


async def test_reads_say_when_text_is_locked(mcp_client, books, session_factory):
    alice = books["alice"]
    unlocked = await tool(mcp_client, alice, "get_scene", scene_id=str(books["s2"].id))
    assert unlocked["locked"] is False and unlocked["lock_level"] is None

    await _set_lock(session_factory, Scene, books["s2"].id, books["owner_id"])
    scene = await tool(mcp_client, alice, "get_scene", scene_id=str(books["s2"].id))
    assert scene["locked"] is True and scene["lock_level"] == "scene"

    await _set_lock(session_factory, Chapter, books["c1"].id, books["owner_id"])
    chapter = await tool(mcp_client, alice, "get_chapter", chapter_id=str(books["c1"].id))
    assert chapter["locked"] is True and chapter["lock_level"] == "chapter"
    assert {s["lock_level"] for s in chapter["scenes"]["items"]} <= {"scene", "chapter"}
    assert all(s["locked"] for s in chapter["scenes"]["items"])

    await _set_lock(session_factory, Work, books["work"].id, books["owner_id"])
    work = await tool(mcp_client, alice, "get_work", work_id=str(books["work"].id))
    assert work["locked"] is True and work["lock_level"] == "work"
    section = await tool(mcp_client, alice, "get_section", section_id=str(books["prologue"].id))
    assert section["lock_level"] == "work"
    context = await tool(mcp_client, alice, "get_editorial_context", scene_id=str(books["s3"].id))
    assert context["target"]["locked"] is True


async def test_trashed_scenes_are_invisible_to_mcp(mcp_client, books, session_factory):
    """The trash filter covers MCP reads too: lists, reads, search, and history."""
    from app.services.trash import trash_scene

    async with session_factory() as db:
        await trash_scene(db, await db.get(Scene, books["s1"].id), books["owner_id"])
        await db.commit()
    alice, s1 = books["alice"], str(books["s1"].id)
    assert (await tool(mcp_client, alice, "get_scene", scene_id=s1))["error"]["code"] == "NOT_FOUND"
    history = await tool(mcp_client, alice, "list_scene_revisions", scene_id=s1)
    assert history["error"]["code"] == "NOT_FOUND"
    chapter = await tool(mcp_client, alice, "get_chapter", chapter_id=str(books["c1"].id))
    assert s1 not in [s["id"] for s in chapter["scenes"]["items"]]
    found = await tool(mcp_client, alice, "search_manuscript", query="counted doors")
    assert all(m["scene_id"] != s1 for m in found["items"])
