"""The MCP endpoint (phase 0 of docs/mcp-design.md).

A fake Entra tenant signs real RS256 tokens; the app is built through
create_app() with MCP switched on, so the routing, the SDK's auth middleware,
the token verifier, and the grant lookup are all the real ones. Only the
signing-key fetch is replaced. Every request goes through the SDK's
Streamable HTTP transport as a client would send it.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient

import app.main as main
from app.mcp_server import config as mcp_config
from app.mcp_server.config import MCPConfigError, MCPSettings, load_settings, validate
from app.models.integration_grant import IntegrationGrant
from app.models.series import Series
from app.models.user import User
from app.models.work import Work
from app.services import auth as auth_service
from app.services import oidc

TENANT = "11111111-2222-4333-8444-555555555555"
OTHER_TENANT = "99999999-2222-4333-8444-555555555555"
# The API app's client ID: a v2 access token's aud is always this GUID.
AUDIENCE = "bbbbbbbb-0000-4000-8000-0000000000aa"
# One client per account, as the operator assigns them (TYPECAST_MCP_CLIENTS).
CLIENT = "aaaaaaaa-0000-4000-8000-000000000001"  # alice's relay
BOB_CLIENT = "aaaaaaaa-0000-4000-8000-000000000003"
ADMIN_CLIENT = "aaaaaaaa-0000-4000-8000-000000000004"
TESTER_CLIENT = "aaaaaaaa-0000-4000-8000-000000000005"  # conftest's test_user
OTHER_CLIENT = "aaaaaaaa-0000-4000-8000-000000000002"  # allowed for nobody
CLIENT_OF = {"alice": CLIENT, "bob": BOB_CLIENT, "admin": ADMIN_CLIENT}
# Fixed account IDs, so the operator can assign clients to them (TYPECAST_MCP_CLIENTS).
ACCOUNT_ID = {
    "alice@example.com": uuid.UUID("11111111-aaaa-4aaa-8aaa-000000000001"),
    "bob@example.com": uuid.UUID("11111111-aaaa-4aaa-8aaa-000000000002"),
    "root@example.com": uuid.UUID("11111111-aaaa-4aaa-8aaa-000000000003"),
}
KID = "test-key"
HOST = "typecast.test"
RESOURCE = f"https://{HOST}/mcp"
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _env() -> dict[str, str]:
    return {
        "TYPECAST_MCP_ENABLED": "1",
        "TYPECAST_MCP_RESOURCE_URL": RESOURCE,
        "TYPECAST_MCP_TENANT": TENANT,
        "TYPECAST_MCP_AUDIENCE": AUDIENCE,
        "TYPECAST_MCP_CLIENTS": ",".join(
            [
                f"{CLIENT}={ACCOUNT_ID['alice@example.com']}",
                f"{BOB_CLIENT}={ACCOUNT_ID['bob@example.com']}",
                f"{ADMIN_CLIENT}={ACCOUNT_ID['root@example.com']}",
                # Legacy email binding, still accepted for one rollout.
                f"{TESTER_CLIENT}=tester@typecast.local",
            ]
        ),
        "TYPECAST_MCP_ALLOWED_HOSTS": HOST,
    }


def token(subject: str, *, key=_KEY, kid=KID, alg="RS256", **overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "tid": TENANT,
        "oid": subject,
        "sub": subject,
        "azp": CLIENT,
        "ver": "2.0",
        "idtyp": "app",
        "roles": ["Typecast.Read"],
        "iat": now,
        "nbf": now,
        "exp": now + 3600,
    }
    for name, value in overrides.items():
        if value is None:
            claims.pop(name, None)
        else:
            claims[name] = value
    return jwt.encode(claims, key, algorithm=alg, headers={"kid": kid})


@pytest.fixture(autouse=True)
def fake_tenant_keys(monkeypatch):
    """Serve the tenant's one signing key, as oidc._signing_key would after discovery."""

    async def signing_key(provider, kid):
        if kid != KID:
            raise oidc.OIDCError(401, "unknown key")
        return _KEY.public_key()

    monkeypatch.setattr(oidc, "_signing_key", signing_key)


@pytest.fixture
def mcp_app(monkeypatch, session_factory):
    for name, value in _env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(auth_service, "AUTH_MODE", "multi")
    monkeypatch.setattr(main, "async_session_factory", session_factory)
    return main.create_app()


@pytest_asyncio.fixture
async def mcp_client(mcp_app):
    # The SDK's session manager is a task group, which must be exited by the task
    # that entered it; pytest-asyncio runs fixture setup and teardown in different
    # tasks. So it runs in its own task for the fixture's lifetime, as the app's
    # lifespan would run it in production.
    ready, stop = asyncio.Event(), asyncio.Event()

    async def run_session_manager():
        async with mcp_app.state.mcp_server.session_manager.run():
            ready.set()
            await stop.wait()

    task = asyncio.create_task(run_session_manager())
    await ready.wait()
    async with AsyncClient(
        transport=ASGITransport(app=mcp_app), base_url=f"http://{HOST}"
    ) as client:
        yield client
    stop.set()
    await task


def _user(email: str, *, admin=False, active=True) -> User:
    return User(
        id=ACCOUNT_ID.get(email) or uuid.uuid4(),
        email=email,
        username=email.split("@")[0],
        display_name=email.split("@")[0],
        hashed_password="x",
        is_admin=admin,
        is_active=active,
    )


@pytest_asyncio.fixture
async def library(session_factory):
    """Alice and Bob each own works; the administrator owns one. Each has a grant."""
    alice, bob, admin = (
        _user("alice@example.com"),
        _user("bob@example.com"),
        _user("root@example.com", admin=True),
    )
    series = Series(id=uuid.uuid4(), title="Alice's Saga", user_id=alice.id)
    works = [
        Work(
            id=uuid.uuid4(),
            title="Second",
            author="A",
            user_id=alice.id,
            series_id=series.id,
            sort_order=1,
        ),
        Work(
            id=uuid.uuid4(),
            title="First",
            author="A",
            user_id=alice.id,
            series_id=series.id,
            sort_order=0,
        ),
        Work(id=uuid.uuid4(), title="Standalone", author="A", user_id=alice.id),
        Work(id=uuid.uuid4(), title="Bob's", author="B", user_id=bob.id),
        Work(id=uuid.uuid4(), title="Admin's", author="R", user_id=admin.id),
    ]
    subjects = {name: str(uuid.uuid4()) for name in ("alice", "bob", "admin")}
    grants = {
        name: IntegrationGrant(
            id=uuid.uuid4(),
            user_id=u.id,
            issuer=ISSUER,
            subject=subjects[name],
            client_id=CLIENT_OF[name],
            label=name,
            scopes=list(mcp_config.READ_SCOPES),
        )
        for name, u in (("alice", alice), ("bob", bob), ("admin", admin))
    }
    async with session_factory() as db:
        db.add_all([alice, bob, admin])
        await db.commit()
        db.add(series)
        await db.commit()
        db.add_all(works + list(grants.values()))
        await db.commit()
    return {
        "alice": alice,
        "bob": bob,
        "admin": admin,
        "series": series,
        "works": works,
        "subjects": subjects,
        "grants": grants,
    }


async def rpc(client, method, params=None, *, bearer=None, host=None):
    headers = dict(HEADERS)
    if bearer:
        headers["authorization"] = f"Bearer {bearer}"
    if host:
        headers["host"] = host
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return await client.post("/mcp", json=body, headers=headers)


async def call(client, bearer, tool, arguments=None):
    resp = await rpc(
        client, "tools/call", {"name": tool, "arguments": arguments or {}}, bearer=bearer
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


# --- transport and discovery -----------------------------------------------------------


async def test_no_token_gets_the_standard_challenge(mcp_client):
    resp = await rpc(mcp_client, "tools/list")
    assert resp.status_code == 401
    challenge = resp.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert (
        f'resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp"' in challenge
    )


async def test_protected_resource_metadata_names_the_tenant(mcp_client):
    resp = await mcp_client.get("/.well-known/oauth-protected-resource/mcp")
    assert resp.status_code == 200
    meta = resp.json()
    assert meta["resource"] == RESOURCE
    assert meta["authorization_servers"] == [ISSUER]
    assert "library:read" in meta["scopes_supported"]


async def test_tools_list_offers_reads_and_one_additive_write(mcp_client, library):
    resp = await rpc(mcp_client, "tools/list", bearer=token(library["subjects"]["alice"]))
    assert resp.status_code == 200, resp.text
    tools = {t["name"]: t for t in resp.json()["result"]["tools"]}
    assert set(tools) == {
        "get_profile",
        "list_works",
        "list_series",
        "get_work",
        "list_chapters",
        "get_chapter",
        "get_scene",
        "get_section",
        "search_manuscript",
        "list_codex_entries",
        "get_codex_entry",
        "list_comments",
        "get_editorial_context",
        "list_scene_revisions",
        "get_scene_revision",
        "list_section_revisions",
        "get_section_revision",
        "add_comments",
    }
    # The only tool that is not read-only adds comments and never changes prose.
    for name, tool in tools.items():
        assert tool["annotations"]["readOnlyHint"] is (name != "add_comments")
        assert tool["annotations"]["destructiveHint"] is False


async def test_a_tool_call_is_one_request_without_initialize(mcp_client, library):
    """What lets a ChatGPT Site relay forward calls unchanged (design 12.2, A1)."""
    result = await call(mcp_client, token(library["subjects"]["alice"]), "get_profile")
    assert result["isError"] is False


async def test_a_forged_host_is_refused(mcp_client, library):
    resp = await rpc(
        mcp_client, "tools/list", bearer=token(library["subjects"]["alice"]), host="evil.example"
    )
    assert resp.status_code == 421


# --- what a granted client sees ---------------------------------------------------------


async def test_get_profile_names_the_granted_account(mcp_client, library):
    result = await call(mcp_client, token(library["subjects"]["alice"]), "get_profile")
    profile = result["structuredContent"]
    assert profile["account_id"] == str(library["alice"].id)
    assert profile["grant_id"] == str(library["grants"]["alice"].id)
    assert set(profile["scopes"]) == set(mcp_config.READ_SCOPES)


async def test_list_works_returns_only_the_granted_accounts_works_in_order(mcp_client, library):
    result = await call(mcp_client, token(library["subjects"]["alice"]), "list_works")
    page = result["structuredContent"]
    assert [w["title"] for w in page["items"]] == ["First", "Second", "Standalone"]
    assert page["total"] == 3 and page["next_offset"] is None
    assert all(w["editor_path"] == f"/work/{w['id']}" for w in page["items"])


@pytest.mark.parametrize("who", ["bob", "admin"])
async def test_each_grant_sees_its_own_library_and_the_admin_gets_no_exception(
    mcp_client, library, who
):
    result = await call(
        mcp_client, token(library["subjects"][who], azp=CLIENT_OF[who]), "list_works"
    )
    titles = [w["title"] for w in result["structuredContent"]["items"]]
    assert titles == [{"bob": "Bob's", "admin": "Admin's"}[who]]


async def test_series_filter_and_paging(mcp_client, library):
    bearer = token(library["subjects"]["alice"])
    result = await call(
        mcp_client, bearer, "list_works", {"series_id": str(library["series"].id), "limit": 1}
    )
    page = result["structuredContent"]
    assert [w["title"] for w in page["items"]] == ["First"] and page["next_offset"] == 1
    result = await call(
        mcp_client, bearer, "list_works", {"series_id": str(library["series"].id), "offset": 1}
    )
    assert [w["title"] for w in result["structuredContent"]["items"]] == ["Second"]


async def test_another_accounts_series_yields_nothing(mcp_client, library):
    result = await call(
        mcp_client,
        token(library["subjects"]["bob"], azp=BOB_CLIENT),
        "list_works",
        {"series_id": str(library["series"].id)},
    )
    assert result["structuredContent"]["items"] == []


async def test_a_limit_over_the_maximum_is_an_argument_error(mcp_client, library):
    result = await call(
        mcp_client, token(library["subjects"]["alice"]), "list_works", {"limit": 1000}
    )
    assert result["isError"] is True


async def test_the_grant_records_its_last_use(mcp_client, library, session_factory):
    await call(mcp_client, token(library["subjects"]["alice"]), "get_profile")
    async with session_factory() as db:
        grant = await db.get(IntegrationGrant, library["grants"]["alice"].id)
    assert grant.last_used_at is not None


# --- tokens and grants that must be refused -----------------------------------------------


def _refused_tokens(subject: str) -> dict[str, str]:
    now = int(time.time())
    return {
        "wrong issuer": token(subject, iss="https://login.example.com/v2.0"),
        "another tenant": token(
            subject, iss=f"https://login.microsoftonline.com/{OTHER_TENANT}/v2.0", tid=OTHER_TENANT
        ),
        "tenant claim mismatch": token(subject, tid=OTHER_TENANT),
        "wrong audience": token(subject, aud="api://something-else"),
        "an ID token for the sign-in app": token(subject, aud="00000000-sign-in-app", roles=None),
        "expired": token(subject, iat=now - 7200, nbf=now - 7200, exp=now - 3600),
        "not yet valid": token(subject, nbf=now + 3600),
        "signed by another key": token(subject, key=_OTHER_KEY),
        "unknown key id": token(subject, kid="other"),
        "no role": token(subject, roles=None),
        "an unrelated role": token(subject, roles=["Something.Else"]),
        "a client not allowed": token(subject, azp=OTHER_CLIENT),
        "another account's client": token(subject, azp=BOB_CLIENT),
        "no subject": token(subject, oid=None),
        "a v1 token": token(subject, ver="1.0"),
        "the v1 issuer": token(subject, iss=f"https://sts.windows.net/{TENANT}/"),
        "the API's URI as audience": token(subject, aud=f"api://{AUDIENCE}"),
        "no idtyp (app-only only inferred from roles)": token(subject, idtyp=None),
        "a delegated user token": token(subject, idtyp="user", scp="Typecast.Read", roles=None),
        "app-only with a delegated scope as well": token(subject, scp="Typecast.Read"),
        "no tenant claim": token(subject, tid=None),
        "no azp": token(subject, azp=None),
    }


@pytest.mark.parametrize("case", sorted(_refused_tokens("x")))
async def test_refused_tokens_get_401(mcp_client, library, case):
    bad = _refused_tokens(library["subjects"]["alice"])[case]
    resp = await rpc(mcp_client, "tools/list", bearer=bad)
    assert resp.status_code == 401, (case, resp.text)


async def test_hmac_and_none_algorithms_are_refused(mcp_client, library):
    subject = library["subjects"]["alice"]
    claims = jwt.decode(token(subject), options={"verify_signature": False})
    forged = jwt.encode(claims, "not-a-key", algorithm="HS256", headers={"kid": KID})
    unsigned = jwt.encode(claims, None, algorithm="none", headers={"kid": KID})
    for bad in (forged, unsigned):
        assert (await rpc(mcp_client, "tools/list", bearer=bad)).status_code == 401


async def test_a_typecast_session_token_is_not_an_mcp_credential(mcp_client, library):
    session = auth_service.create_access_token(library["alice"].id)
    assert (await rpc(mcp_client, "tools/list", bearer=session)).status_code == 401


async def test_a_valid_token_without_a_grant_is_refused(mcp_client, library):
    assert (await rpc(mcp_client, "tools/list", bearer=token(str(uuid.uuid4())))).status_code == 401


@pytest.mark.parametrize("change", ["revoked", "expired", "other client", "inactive account"])
async def test_grant_state_is_checked_on_every_call(mcp_client, library, session_factory, change):
    bearer = token(library["subjects"]["alice"])
    assert (await rpc(mcp_client, "tools/list", bearer=bearer)).status_code == 200
    async with session_factory() as db:
        grant = await db.get(IntegrationGrant, library["grants"]["alice"].id)
        if change == "revoked":
            grant.revoked_at = datetime.now(UTC)
        elif change == "expired":
            grant.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        elif change == "other client":
            grant.client_id = OTHER_CLIENT
        else:
            (await db.get(User, library["alice"].id)).is_active = False
        await db.commit()
    assert (await rpc(mcp_client, "tools/list", bearer=bearer)).status_code == 401


async def test_a_grant_without_library_read_cannot_list(mcp_client, library, session_factory):
    async with session_factory() as db:
        (await db.get(IntegrationGrant, library["grants"]["alice"].id)).scopes = ["manuscript:read"]
        await db.commit()
    resp = await rpc(mcp_client, "tools/list", bearer=token(library["subjects"]["alice"]))
    assert resp.status_code == 403  # authenticated, but lacking the scope /mcp requires


# --- configuration ----------------------------------------------------------------------


def test_disabled_by_default():
    assert load_settings({}).enabled is False


async def test_disabled_mcp_is_a_plain_404(monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<html>app</html>")
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    monkeypatch.delenv("TYPECAST_MCP_ENABLED", raising=False)
    app = main.create_app()
    assert app.state.mcp_server is None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://x") as client:
        for path in ("/mcp", "/.well-known/oauth-protected-resource/mcp"):
            resp = await client.post(path, json={}) if path == "/mcp" else await client.get(path)
            assert resp.status_code in (404, 405), path
            assert "<html>" not in resp.text, path
        assert (await client.get("/settings")).text == "<html>app</html>"  # SPA still served


async def test_enabled_mcp_leaves_the_spa_alone(monkeypatch, tmp_path, session_factory):
    (tmp_path / "index.html").write_text("<html>app</html>")
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    for name, value in _env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(auth_service, "AUTH_MODE", "multi")
    monkeypatch.setattr(main, "async_session_factory", session_factory)
    app = main.create_app()
    async with app.state.mcp_server.session_manager.run():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=f"http://{HOST}"
        ) as client:
            assert (await client.get("/work/abc")).text == "<html>app</html>"
            assert (await rpc(client, "tools/list")).status_code == 401


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"TYPECAST_MCP_TENANT": "common"}, "one directory"),
        ({"TYPECAST_MCP_TENANT": ""}, "one directory"),
        ({"TYPECAST_MCP_AUDIENCE": ""}, "AUDIENCE"),
        ({"TYPECAST_MCP_CLIENTS": ""}, "TYPECAST_MCP_CLIENTS is not set"),
        ({"TYPECAST_MCP_CLIENTS": CLIENT}, "<client id>=<account id>"),
        ({"TYPECAST_MCP_CLIENTS": "relay=alice@example.com"}, "<client id>=<account id>"),
        ({"TYPECAST_MCP_CLIENTS": f"{CLIENT}=not-an-id"}, "<client id>=<account id>"),
        (
            {
                "TYPECAST_MCP_CLIENTS": (
                    f"{CLIENT}=alice@example.com,{CLIENT.upper()}=bob@example.com"
                )
            },
            "more than once",
        ),
        ({"TYPECAST_MCP_AUDIENCE": f"api://{AUDIENCE}"}, "client ID"),
        ({"TYPECAST_MCP_ALLOWED_HOSTS": ""}, "ALLOWED_HOSTS"),
        ({"TYPECAST_MCP_RESOURCE_URL": "http://typecast.test/mcp"}, "https"),
        ({"TYPECAST_MCP_CALLS_PER_MINUTE": "lots"}, "whole numbers"),
        (
            {"TYPECAST_MCP_CALLS_PER_MINUTE": "100", "TYPECAST_MCP_CALLS_PER_DAY": "50"},
            "minute <= day",
        ),
        ({"TYPECAST_MCP_RESOURCE_URL": "https://typecast.test/api"}, "end in /mcp"),
    ],
)
def test_incomplete_configuration_stops_startup(override, message):
    settings = load_settings({**_env(), **override})
    with pytest.raises(MCPConfigError, match=message):
        validate(settings, "multi")


def test_local_mode_never_serves_mcp():
    """Local mode signs every caller in as the local user; /mcp must not inherit that."""
    with pytest.raises(MCPConfigError, match="local"):
        validate(load_settings(_env()), "local")


def test_only_the_tenants_v2_issuer_is_used():
    assert MCPSettings(enabled=True, tenant=TENANT).issuer == ISSUER


def test_each_client_is_assigned_to_one_account():
    s = load_settings(_env())
    assert s.owner_of(CLIENT.upper()) == str(ACCOUNT_ID["alice@example.com"])
    assert s.owner_of(OTHER_CLIENT) is None
    assert CLIENT in s.allowed_clients and OTHER_CLIENT not in s.allowed_clients


async def test_reassigning_a_client_cuts_off_its_earlier_grant(
    monkeypatch, session_factory, library
):
    """The operator moves alice's relay to bob: alice's grant stops working at once."""
    for name, value in _env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("TYPECAST_MCP_CLIENTS", f"{CLIENT}={ACCOUNT_ID['bob@example.com']}")
    monkeypatch.setattr(auth_service, "AUTH_MODE", "multi")
    monkeypatch.setattr(main, "async_session_factory", session_factory)
    app = main.create_app()
    async with app.state.mcp_server.session_manager.run():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url=f"http://{HOST}"
        ) as client:
            resp = await rpc(client, "tools/list", bearer=token(library["subjects"]["alice"]))
    assert resp.status_code == 401


async def test_concurrent_calls_from_two_grants_never_see_each_others_library(mcp_client, library):
    """The acting account is request-local: interleaved calls cannot bleed into each other."""
    alice = token(library["subjects"]["alice"])
    bob = token(library["subjects"]["bob"], azp=BOB_CLIENT)

    async def titles(bearer):
        result = await call(mcp_client, bearer, "list_works")
        return sorted(w["title"] for w in result["structuredContent"]["items"])

    results = await asyncio.gather(*[titles(alice if i % 2 == 0 else bob) for i in range(40)])
    for i, got in enumerate(results):
        assert got == (["First", "Second", "Standalone"] if i % 2 == 0 else ["Bob's"]), i


# --- the grants API ---------------------------------------------------------------------


@pytest_asyncio.fixture
async def grants_client(mcp_app, session_factory, test_user):
    from app.api.deps import get_current_user
    from app.db.engine import get_db

    async def override_db():
        async with session_factory() as session:
            yield session

    mcp_app.dependency_overrides[get_db] = override_db
    mcp_app.dependency_overrides[get_current_user] = lambda: test_user
    async with AsyncClient(
        transport=ASGITransport(app=mcp_app), base_url=f"http://{HOST}"
    ) as client:
        yield client


async def test_author_creates_lists_and_revokes_a_grant(grants_client):
    status = (await grants_client.get("/api/integrations/status")).json()
    assert status == {"enabled": True, "resource_url": RESOURCE, "issuer": ISSUER}
    subject = str(uuid.uuid4()).upper()
    created = await grants_client.post(
        "/api/integrations",
        json={"label": "ChatGPT relay", "subject": subject, "client_id": TESTER_CLIENT.upper()},
    )
    assert created.status_code == 201, created.text
    grant = created.json()
    assert grant["subject"] == subject.lower() and grant["issuer"] == ISSUER
    assert grant["client_id"] == TESTER_CLIENT
    assert set(grant["scopes"]) == set(mcp_config.READ_SCOPES)
    assert [g["id"] for g in (await grants_client.get("/api/integrations")).json()] == [grant["id"]]
    revoked = await grants_client.delete(f"/api/integrations/{grant['id']}")
    assert revoked.status_code == 200 and revoked.json()["revoked_at"]


async def test_one_client_cannot_be_granted_twice(grants_client):
    body = {"label": "relay", "subject": str(uuid.uuid4()), "client_id": TESTER_CLIENT}
    assert (await grants_client.post("/api/integrations", json=body)).status_code == 201
    assert (await grants_client.post("/api/integrations", json=body)).status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        {"label": "x", "subject": "not-a-guid", "client_id": TESTER_CLIENT},
        {"label": "", "subject": str(uuid.uuid4()), "client_id": TESTER_CLIENT},
        {"label": "x", "subject": str(uuid.uuid4())},
        {
            "label": "x",
            "subject": str(uuid.uuid4()),
            "client_id": TESTER_CLIENT,
            "scopes": ["manuscript:write"],
        },
        {
            "label": "x",
            "subject": str(uuid.uuid4()),
            "client_id": TESTER_CLIENT,
            "user_id": str(uuid.uuid4()),
        },
    ],
)
async def test_grant_requests_are_validated(grants_client, body):
    """Scopes and the owning account are never caller-selectable."""
    assert (await grants_client.post("/api/integrations", json=body)).status_code == 422


async def test_re_adding_a_revoked_client_reactivates_your_grant(grants_client):
    body = {"label": "relay", "subject": str(uuid.uuid4()), "client_id": TESTER_CLIENT}
    first = (await grants_client.post("/api/integrations", json=body)).json()
    await grants_client.delete(f"/api/integrations/{first['id']}")
    again = await grants_client.post("/api/integrations", json={**body, "label": "relay again"})
    assert again.status_code == 201
    assert again.json()["id"] == first["id"] and again.json()["revoked_at"] is None
    grants = (await grants_client.get("/api/integrations")).json()
    assert [(g["label"], g["revoked_at"]) for g in grants] == [("relay again", None)]


async def test_a_client_held_by_another_account_cannot_be_taken_over(grants_client, library):
    """Alice's relay subject never moves to another account."""
    body = {"label": "x", "subject": library["subjects"]["alice"], "client_id": TESTER_CLIENT}
    assert (await grants_client.post("/api/integrations", json=body)).status_code == 409


@pytest.mark.parametrize("client_id", [CLIENT, OTHER_CLIENT])
async def test_an_author_cannot_claim_a_client_not_assigned_to_them(grants_client, client_id):
    """Alice's relay, or a client assigned to nobody: refused, so no one can bind
    someone else's relay to their own library."""
    body = {"label": "x", "subject": str(uuid.uuid4()), "client_id": client_id}
    assert (await grants_client.post("/api/integrations", json=body)).status_code == 403


async def test_grants_cannot_be_created_with_mcp_off(client):
    resp = await client.post(
        "/api/integrations",
        json={"label": "x", "subject": str(uuid.uuid4()), "client_id": TESTER_CLIENT},
    )
    assert resp.status_code == 409
    assert (await client.get("/api/integrations/status")).json()["enabled"] is False


# --- backups never carry grants -------------------------------------------------------


async def test_backups_never_export_grants(engine, library):
    from app.services import portable

    async with engine.connect() as conn:
        exported = await portable.export_rows(conn)
    assert "integration_grants" not in exported
    assert exported["works"], "the export itself still has content"


async def test_a_restore_clears_grants_and_ignores_any_in_the_archive(
    engine, library, session_factory
):
    from sqlalchemy import func, select

    from app.services import portable

    async with engine.connect() as conn:
        exported = await portable.export_rows(conn)
    # A hand-made archive that tries to install a grant for the attacker's client.
    exported["integration_grants"] = [
        {
            "id": str(uuid.uuid4()),
            "user_id": str(library["alice"].id),
            "issuer": ISSUER,
            "subject": str(uuid.uuid4()),
            "client_id": None,
            "label": "planted",
            "scopes": list(mcp_config.READ_SCOPES),
            "created_at": None,
            "updated_at": None,
            "expires_at": None,
            "revoked_at": None,
            "last_used_at": None,
        }
    ]
    summary = portable.LoadSummary(mode="replace")
    decoded = portable.decode_rows(exported, summary)
    async with engine.begin() as conn:
        await portable.replace_rows(conn, decoded, summary, can_decrypt=lambda _v: True)
    async with session_factory() as db:
        assert (
            await db.execute(select(func.count()).select_from(IntegrationGrant))
        ).scalar_one() == 0
        assert (await db.execute(select(func.count()).select_from(Work))).scalar_one() == len(
            library["works"]
        )


async def test_an_account_id_binding_survives_an_email_change(mcp_client, library, session_factory):
    async with session_factory() as db:
        (await db.get(User, library["alice"].id)).email = "alice.renamed@example.com"
        await db.commit()
    result = await call(mcp_client, token(library["subjects"]["alice"]), "get_profile")
    assert result["structuredContent"]["account_id"] == str(library["alice"].id)


async def test_a_new_account_reusing_an_email_does_not_inherit_the_client(
    grants_client, library, session_factory, test_user
):
    """Alice moves to a new address and someone else signs up as her old one: alice's
    relay is assigned to her account ID, so the newcomer cannot claim it."""
    async with session_factory() as db:
        (await db.get(User, library["alice"].id)).email = "alice.renamed@example.com"
        (await db.get(User, test_user.id)).email = "alice@example.com"
        await db.commit()
    body = {"label": "x", "subject": str(uuid.uuid4()), "client_id": CLIENT}
    assert (await grants_client.post("/api/integrations", json=body)).status_code == 403


async def test_a_legacy_email_binding_follows_the_address(mcp_app, session_factory, test_user):
    """The deprecated form: why account IDs replace it. Renaming the account cuts off
    a client bound by email."""
    settings = mcp_app.state.mcp_settings
    assert settings.assigned_to(TESTER_CLIENT, test_user.id, "tester@typecast.local")
    assert not settings.assigned_to(TESTER_CLIENT, test_user.id, "renamed@typecast.local")
    assert not settings.assigned_to(TESTER_CLIENT, uuid.uuid4(), "someone@else")


def test_rate_limits_are_configurable():
    s = load_settings(
        {**_env(), "TYPECAST_MCP_CALLS_PER_MINUTE": "5", "TYPECAST_MCP_CALLS_PER_DAY": "50"}
    )
    validate(s, "multi")
    assert (s.calls_per_minute, s.calls_per_day) == (5, 50)
