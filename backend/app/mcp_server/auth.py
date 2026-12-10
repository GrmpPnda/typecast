"""Access-token verification for /mcp.

A token is accepted only if all of these hold, in order:

1. It is an RS256 JWT signed by a key from the configured tenant's JWKS (the
   discovery and key cache in app.services.oidc, reused).
2. It is a v2 token (ver 2.0) whose issuer is exactly the tenant's v2 issuer,
   whose tid is that tenant, whose audience is the configured API client ID,
   and which is within exp/nbf (5 minutes' leeway).
3. It is an app-only token: idtyp is "app" (an optional claim the API app
   registration must request) and it carries no delegated scp. App-only is
   never inferred from roles alone; delegated tokens are refused until they
   have their own validation path.
4. It was issued to an allowed client (azp).
5. It carries an app role that maps to Typecast scopes.
6. An active integration grant exists for its (issuer, oid); the grant is not
   revoked or expired; it names the same client; its account is active; and
   that account is the one the operator assigned the client to.

The effective scopes are the token's mapped scopes intersected with the
grant's. Anything else is None, which the SDK answers with 401. That covers
Typecast's own session tokens (HMAC, no kid), ID tokens (wrong audience, no
role), cookies, and proxy headers, none of which are ever consulted here.

Nothing the caller sends selects the account: the grant does.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import jwt
from sqlalchemy import select

from app.mcp_server.config import ROLE_SCOPES, MCPSettings
from app.models.integration_grant import IntegrationGrant
from app.models.user import User
from app.services import oidc

logger = logging.getLogger("typecast.mcp")

_CLOCK_SKEW = 300
# Claims put on the SDK's AccessToken for tool handlers to read. Set only here.
USER_CLAIM = "typecast_user_id"
GRANT_CLAIM = "typecast_grant_id"


class EntraTokenVerifier:
    """Implements the SDK's TokenVerifier protocol."""

    def __init__(self, settings: MCPSettings, session_factory):
        self.settings = settings
        self.session_factory = session_factory
        # Keyed by provider id in oidc's cache, so it never shares the sign-in
        # providers' cached documents.
        self.provider = oidc.Provider(
            id="mcp-entra",
            name="Microsoft Entra ID",
            client_id="",
            client_secret="",
            discovery_url=settings.discovery_url,
            tenant=settings.tenant,
        )

    async def verify_token(self, token: str):
        from mcp.server.auth.provider import AccessToken

        claims = await self._claims(token)
        if claims is None:
            return None
        scopes = self._token_scopes(claims)
        if not scopes:
            logger.warning(
                "MCP token refused: no Typecast role or scope (client %s)", claims.get("_client")
            )
            return None
        grant = await self._grant(claims)
        if grant is None:
            return None
        effective = sorted(scopes & set(grant.scopes or []))
        if not effective:
            logger.warning(
                "MCP token refused: grant %s allows none of the token's scopes", grant.id
            )
            return None
        logger.info("MCP call authorized: grant %s, scopes %s", grant.id, ",".join(effective))
        return AccessToken(
            token=token,
            client_id=claims["_client"],
            scopes=effective,
            expires_at=int(claims["exp"]),
            resource=self.settings.resource_url,
            subject=str(claims["oid"]),
            claims={
                "iss": self.settings.issuer,
                USER_CLAIM: str(grant.user_id),
                GRANT_CLAIM: str(grant.id),
            },
        )

    async def _claims(self, token: str) -> dict | None:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            logger.warning("MCP token refused: not a JWT")
            return None
        if header.get("alg") != "RS256" or not header.get("kid"):
            logger.warning("MCP token refused: algorithm %s", header.get("alg"))
            return None
        try:
            key = await oidc._signing_key(self.provider, header["kid"])
        except oidc.OIDCError as exc:
            logger.warning("MCP token refused: signing key unavailable (%s)", exc)
            return None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=list(self.settings.audiences),
                leeway=_CLOCK_SKEW,
                options={
                    "verify_iss": False,
                    "require": ["iss", "aud", "exp", "nbf", "iat", "oid", "tid", "ver", "azp"],
                },
            )
        except jwt.PyJWTError as exc:
            logger.warning("MCP token refused: %s", exc)
            return None
        issuer = str(claims.get("iss", ""))
        if claims.get("ver") != "2.0" or issuer != self.settings.issuer:
            logger.warning("MCP token refused: version %s, issuer %s", claims.get("ver"), issuer)
            return None
        if str(claims.get("tid", "")).lower() != self.settings.tenant.lower():
            logger.warning("MCP token refused: tenant %s", claims.get("tid"))
            return None
        if claims.get("idtyp") != "app" or "scp" in claims:
            # Delegated (user) tokens carry scp and idtyp "user". They are a
            # different trust decision and get their own path later.
            logger.warning(
                "MCP token refused: not an app-only token (idtyp %s)", claims.get("idtyp")
            )
            return None
        client = str(claims.get("azp", "")).lower()
        if client not in self.settings.allowed_clients:
            logger.warning("MCP token refused: client %s is not allowed", client or "(none)")
            return None
        claims["_client"] = client
        return claims

    @staticmethod
    def _token_scopes(claims: dict) -> set[str]:
        granted: set[str] = set()
        roles = claims.get("roles") or []
        if not isinstance(roles, list):
            return granted
        for name in roles:
            granted.update(ROLE_SCOPES.get(name, ()))
        return granted

    async def _grant(self, claims: dict) -> IntegrationGrant | None:
        now = datetime.now(UTC)
        async with self.session_factory() as db:
            grant = (
                await db.execute(
                    select(IntegrationGrant).where(
                        IntegrationGrant.issuer == self.settings.issuer,
                        IntegrationGrant.subject == str(claims["oid"]),
                    )
                )
            ).scalar_one_or_none()
            if grant is None:
                logger.warning("MCP token refused: no grant for subject %s", claims["oid"])
                return None
            if grant.revoked_at is not None:
                logger.warning("MCP token refused: grant %s is revoked", grant.id)
                return None
            if grant.expires_at is not None and _aware(grant.expires_at) <= now:
                logger.warning("MCP token refused: grant %s expired", grant.id)
                return None
            if (grant.client_id or "").lower() != claims["_client"]:
                logger.warning("MCP token refused: grant %s is for another client", grant.id)
                return None
            user = await db.get(User, grant.user_id)
            if user is None or not user.is_active:
                logger.warning(
                    "MCP token refused: grant %s belongs to an inactive account", grant.id
                )
                return None
            if not self.settings.assigned_to(claims["_client"], user.id, user.email):
                # The operator reassigned the client (or never assigned it to
                # this account): a grant made earlier no longer counts.
                logger.warning(
                    "MCP token refused: client is not assigned to grant %s's account", grant.id
                )
                return None
            grant.last_used_at = now
            await db.commit()
            return grant


def _aware(value: datetime) -> datetime:
    # SQLite hands back naive datetimes for timezone=True columns; they are UTC.
    return value if value.tzinfo else value.replace(tzinfo=UTC)
