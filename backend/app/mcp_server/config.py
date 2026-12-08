"""Settings for the MCP endpoint. Off unless TYPECAST_MCP_ENABLED=1.

Access tokens come from Microsoft Entra ID (docs/mcp-design.md, 12.3). The
tenant, the audience, and the clients allowed to call are all explicit: when
MCP is on, a missing one stops startup rather than accepting more than
intended.

Each allowed client is assigned to one Typecast account by the operator
(TYPECAST_MCP_CLIENTS="<client id>=<account email>"). An author can grant only
a client assigned to them, so nobody can claim someone else's relay, and every
call re-checks the assignment. Only v2 app-only tokens (client credentials) are
accepted for now; delegated tokens need their own validation path first.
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
ROLE_SCOPES: dict[str, tuple[str, ...]] = {"Typecast.Read": READ_SCOPES}


class MCPConfigError(RuntimeError):
    """MCP is switched on but cannot run safely as configured."""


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

    @property
    def issuer(self) -> str:
        """The canonical issuer, used to store and match grants."""
        return f"https://login.microsoftonline.com/{self.tenant}/v2.0"

    @property
    def allowed_clients(self) -> frozenset[str]:
        return frozenset(client for client, _ in self.client_owners)

    def owner_of(self, client_id: str) -> str | None:
        """Email of the account a client may act for, or None if it is not allowed."""
        return dict(self.client_owners).get(client_id.lower())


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
        if not _GUID.match(client) or "@" not in owner:
            problems.append(
                f"TYPECAST_MCP_CLIENTS entry {client!r} must be <client id>=<account email>"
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
