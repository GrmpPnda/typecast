"""Settings for the MCP endpoint. Off unless TYPECAST_MCP_ENABLED=1.

Access tokens come from Microsoft Entra ID (docs/mcp-design.md, 12.3). The
tenant, the audience, and the clients allowed to call are all explicit: when
MCP is on, a missing one stops startup rather than accepting more than
intended.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

logger = logging.getLogger("typecast.mcp")

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# Read-only scopes for phases 0 and 1. A Typecast app role (client credentials)
# or delegated scope (sign-in on behalf of a user) maps to Typecast scopes here;
# anything not listed grants nothing.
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
    allowed_clients: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ()
    discovery_url: str = ""

    @property
    def issuer(self) -> str:
        """The canonical issuer, used to store and match grants."""
        return f"https://login.microsoftonline.com/{self.tenant}/v2.0"

    @property
    def accepted_issuers(self) -> frozenset[str]:
        # Entra issues v1 or v2 access tokens depending on the API registration's
        # requestedAccessTokenVersion. Both are pinned to the one tenant.
        return frozenset({self.issuer, f"https://sts.windows.net/{self.tenant}/"})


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
        allowed_clients=_split(source.get("TYPECAST_MCP_ALLOWED_CLIENTS", "")),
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
    if not settings.allowed_clients:
        problems.append("TYPECAST_MCP_ALLOWED_CLIENTS is not set")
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
