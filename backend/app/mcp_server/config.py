"""Settings for the MCP endpoint. Off unless TYPECAST_MCP_ENABLED=1.

Access tokens come from Microsoft Entra ID (docs/mcp-design.md, 12.3). The
tenant, the audience, and the clients allowed to call are all explicit: when
MCP is on, a missing one stops startup rather than accepting more than
intended.

Each allowed client is assigned to one Typecast account by the operator
(TYPECAST_MCP_CLIENTS="<client id>=<account id>", the account's immutable UUID
as get_profile reports it). An author can grant only a client assigned to them,
so nobody can claim someone else's relay, and every call re-checks the
assignment. An email in place of the account ID is still accepted, with a
warning, for one rollout: an email can change hands, so an account renamed or
deleted and recreated under the same address would inherit the client.

Only v2 app-only tokens (client credentials) are accepted for now; delegated
tokens need their own validation path first.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

logger = logging.getLogger("typecast.mcp")

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# Read-only scopes for phases 0 and 1. A Typecast app role maps to Typecast
# scopes here; anything not listed grants nothing.
READ_SCOPES = ("library:read", "manuscript:read", "codex:read", "comments:read")
# Phase 2b (design 15.2): add comments and suggestions; never changes prose.
REVIEW_SCOPES = ("comments:write",)
# A token carries scopes through its app roles; a grant carries the scopes the
# author switched on. A call gets only what both allow (auth.py).
ROLE_SCOPES: dict[str, tuple[str, ...]] = {
    "Typecast.Read": READ_SCOPES,
    "Typecast.Review": REVIEW_SCOPES,
}
# Scopes an author may switch on for a grant, beyond reading.
OPTIONAL_GRANT_SCOPES = frozenset(REVIEW_SCOPES)


class MCPConfigError(RuntimeError):
    """MCP is switched on but cannot run safely as configured."""


def _int(source: Mapping[str, str], key: str, default: int) -> int:
    raw = source.get(key, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return -1  # reported by validate()


def _split(value: str) -> tuple[str, ...]:
    return tuple(v.strip() for v in value.split(",") if v.strip())


@dataclass(frozen=True)
class MCPSettings:
    enabled: bool
    resource_url: str = ""
    tenant: str = ""
    audiences: tuple[str, ...] = ()
    # client (application) ID, lower case -> email of the one account it may act for
    client_owners: tuple[tuple[str, str], ...] = ()
    allowed_hosts: tuple[str, ...] = ()
    discovery_url: str = ""
    # Per grant, in memory, so best effort: they reset on restart (one replica).
    calls_per_minute: int = 60
    calls_per_day: int = 1000
    # Separate, smaller budget for calls that change anything (design 15.7, D29).
    writes_per_hour: int = 30
    writes_per_day: int = 300

    @property
    def issuer(self) -> str:
        """The canonical issuer, used to store and match grants."""
        return f"https://login.microsoftonline.com/{self.tenant}/v2.0"

    @property
    def allowed_clients(self) -> frozenset[str]:
        return frozenset(client for client, _ in self.client_owners)

    def owner_of(self, client_id: str) -> str | None:
        """The account (ID, or legacy email) a client may act for; None if not allowed."""
        return dict(self.client_owners).get(client_id.lower())

    def assigned_to(self, client_id: str, user_id, email: str) -> bool:
        """True if the operator assigned ``client_id`` to this account."""
        owner = self.owner_of(client_id)
        if owner is None:
            return False
        if _GUID.match(owner):
            return owner == str(user_id).lower()
        return owner == (email or "").lower()  # legacy email binding


def load_settings(env: Mapping[str, str] | None = None) -> MCPSettings:
    source = os.environ if env is None else env
    enabled = source.get("TYPECAST_MCP_ENABLED", "0").strip() == "1"
    if not enabled:
        return MCPSettings(enabled=False)
    tenant = source.get("TYPECAST_MCP_TENANT", "").strip()
    settings = MCPSettings(
        enabled=True,
        resource_url=source.get("TYPECAST_MCP_RESOURCE_URL", "").strip().rstrip("/"),
        tenant=tenant,
        audiences=_split(source.get("TYPECAST_MCP_AUDIENCE", "")),
        client_owners=tuple(
            (client.strip().lower(), owner.strip().lower())
            for client, _, owner in (
                entry.partition("=") for entry in _split(source.get("TYPECAST_MCP_CLIENTS", ""))
            )
        ),
        allowed_hosts=_split(source.get("TYPECAST_MCP_ALLOWED_HOSTS", "")),
        calls_per_minute=_int(source, "TYPECAST_MCP_CALLS_PER_MINUTE", 60),
        calls_per_day=_int(source, "TYPECAST_MCP_CALLS_PER_DAY", 1000),
        writes_per_hour=_int(source, "TYPECAST_MCP_WRITES_PER_HOUR", 30),
        writes_per_day=_int(source, "TYPECAST_MCP_WRITES_PER_DAY", 300),
        discovery_url=source.get("TYPECAST_MCP_DISCOVERY_URL", "").strip()
        or f"https://login.microsoftonline.com/{tenant}/v2.0/.well-known/openid-configuration",
    )
    return settings


def validate(settings: MCPSettings, auth_mode: str) -> None:
    """Refuse to start an MCP endpoint that would accept more than intended."""
    if not settings.enabled:
        return
    problems = []
    if auth_mode == "local":
        # Local mode signs every request in as the local user. Nothing that
        # reaches /mcp may inherit that.
        problems.append("TYPECAST_AUTH_MODE is local; MCP needs real accounts (multi or proxy)")
    if not settings.resource_url.startswith("https://") and not settings.resource_url.startswith(
        "http://127.0.0.1"
    ):
        problems.append("TYPECAST_MCP_RESOURCE_URL must be the public https URL of /mcp")
    elif not settings.resource_url.endswith("/mcp"):
        problems.append("TYPECAST_MCP_RESOURCE_URL must end in /mcp")
    if not _GUID.match(settings.tenant):
        # common/organizations/consumers would accept tokens from any tenant.
        problems.append("TYPECAST_MCP_TENANT must be one directory (tenant) ID")
    if not settings.audiences:
        problems.append("TYPECAST_MCP_AUDIENCE is not set")
    elif not all(_GUID.match(a) for a in settings.audiences):
        # A v2 access token's aud is always the API's client ID, never its URI.
        problems.append("TYPECAST_MCP_AUDIENCE must be the API app's client ID (a GUID)")
    if not settings.client_owners:
        problems.append("TYPECAST_MCP_CLIENTS is not set")
    clients = [client for client, _ in settings.client_owners]
    duplicates = sorted({c for c in clients if clients.count(c) > 1})
    if duplicates:
        # dict() would silently keep the last entry; one client, one account.
        problems.append(f"TYPECAST_MCP_CLIENTS assigns {', '.join(duplicates)} more than once")
    for client, owner in settings.client_owners:
        if not _GUID.match(client) or not (_GUID.match(owner) or "@" in owner):
            problems.append(
                f"TYPECAST_MCP_CLIENTS entry {client!r} must be <client id>=<account id>"
            )
        elif not _GUID.match(owner):
            logger.warning(
                "TYPECAST_MCP_CLIENTS assigns client %s by email; use the account ID "
                "(get_profile's account_id), which cannot change hands",
                client,
            )
    if not 1 <= settings.calls_per_minute <= settings.calls_per_day:
        problems.append(
            "TYPECAST_MCP_CALLS_PER_MINUTE and _PER_DAY must be whole numbers, 1 <= minute <= day"
        )
    if not 1 <= settings.writes_per_hour <= settings.writes_per_day:
        problems.append(
            "TYPECAST_MCP_WRITES_PER_HOUR and _PER_DAY must be whole numbers, 1 <= hour <= day"
        )
    if not settings.allowed_hosts:
        problems.append("TYPECAST_MCP_ALLOWED_HOSTS is not set")
    if problems:
        raise MCPConfigError("MCP is enabled but: " + "; ".join(problems))
    logger.info(
        "MCP enabled at %s (tenant %s, %d client(s), hosts %s)",
        settings.resource_url,
        settings.tenant,
        len(settings.allowed_clients),
        ",".join(settings.allowed_hosts),
    )
