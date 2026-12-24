"""Integration grants: which external MCP clients may act for the signed-in author.

Every route acts on the caller's own grants only. Grant IDs in the path go
through enforce_path_ownership like any other resource, so another account's
grant answers 404, administrators included. Grants are created read-only
(phase 0 of docs/mcp-design.md). Reading is fixed; the author switches optional
permissions on per grant (PATCH), never the caller.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.engine import get_db
from app.mcp_server.config import OPTIONAL_GRANT_SCOPES, READ_SCOPES, MCPSettings
from app.models.integration_grant import IntegrationGrant
from app.models.user import User

logger = logging.getLogger("typecast.integrations")
router = APIRouter()

_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class IntegrationStatus(BaseModel):
    enabled: bool
    resource_url: str | None = None
    issuer: str | None = None


class GrantCreate(BaseModel):
    model_config = {"extra": "forbid"}

    label: str = Field(min_length=1, max_length=200)
    subject: str = Field(description="Object ID of the client's service principal in Entra ID")
    client_id: str = Field(description="Application (client) ID; must be assigned to you")

    @field_validator("subject", "client_id")
    @classmethod
    def _guid(cls, value: str) -> str:
        value = value.strip().lower()
        if not _GUID.match(value):
            raise ValueError("must be a GUID such as 00000000-0000-0000-0000-000000000000")
        return value


class GrantScopes(BaseModel):
    """What the author allows a grant to do beyond reading (design 15.2)."""

    model_config = {"extra": "forbid"}

    comments_write: bool = Field(description="May add review comments and suggestions")


class GrantResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: uuid.UUID
    label: str
    issuer: str
    subject: str
    client_id: str | None
    scopes: list[str]
    created_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


def _settings(request: Request) -> MCPSettings:
    return getattr(request.app.state, "mcp_settings", None) or MCPSettings(enabled=False)


@router.get("/status", response_model=IntegrationStatus)
async def status(request: Request):
    s = _settings(request)
    if not s.enabled:
        return IntegrationStatus(enabled=False)
    return IntegrationStatus(enabled=True, resource_url=s.resource_url, issuer=s.issuer)


@router.get("", response_model=list[GrantResponse])
async def list_grants(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = (
        (
            await db.execute(
                select(IntegrationGrant)
                .where(IntegrationGrant.user_id == user.id)
                .order_by(IntegrationGrant.created_at, IntegrationGrant.id)
            )
        )
        .scalars()
        .all()
    )
    return rows


@router.post("", response_model=GrantResponse, status_code=201)
async def create_grant(
    body: GrantCreate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    s = _settings(request)
    if not s.enabled:
        raise HTTPException(status_code=409, detail="MCP is not enabled on this server.")
    # The operator assigns each client to one account; an author cannot claim a
    # client that is not theirs (another author's relay, or one never allowed).
    if not s.assigned_to(body.client_id, user.id, user.email):
        logger.warning(
            "User %s tried to grant client %s, not assigned to them", user.id, body.client_id
        )
        raise HTTPException(
            status_code=403, detail="That client is not assigned to your account on this server."
        )
    existing = (
        await db.execute(
            select(IntegrationGrant).where(
                IntegrationGrant.issuer == s.issuer, IntegrationGrant.subject == body.subject
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.user_id != user.id or existing.revoked_at is None:
            # The same client may act for one account only. Which account holds
            # it is not revealed.
            raise HTTPException(status_code=409, detail="That client already has a grant.")
        # Re-adding a client you revoked turns your own grant back on.
        existing.revoked_at = None
        existing.client_id = body.client_id
        existing.label = body.label.strip()
        existing.scopes = list(READ_SCOPES)
        await db.commit()
        await db.refresh(existing)
        logger.info("Integration grant %s reactivated by user %s", existing.id, user.id)
        return existing
    grant = IntegrationGrant(
        user_id=user.id,
        issuer=s.issuer,
        subject=body.subject,
        client_id=body.client_id,
        label=body.label.strip(),
        scopes=list(READ_SCOPES),
    )
    db.add(grant)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        # The same client may act for one account only. Which account holds it is
        # not revealed.
        raise HTTPException(status_code=409, detail="That client already has a grant.") from None
    await db.refresh(grant)
    logger.info(
        "Integration grant %s created for user %s (subject %s)", grant.id, user.id, grant.subject
    )
    return grant


@router.delete("/{grant_id}", response_model=GrantResponse)
async def revoke_grant(
    grant_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    grant = await db.get(IntegrationGrant, grant_id)
    if grant is None or grant.user_id != user.id:
        raise HTTPException(status_code=404, detail="Not found")
    if grant.revoked_at is None:
        grant.revoked_at = datetime.now(UTC)
        await db.commit()
        await db.refresh(grant)
        logger.info("Integration grant %s revoked by user %s", grant.id, user.id)
    return grant


@router.patch("/{grant_id}", response_model=GrantResponse)
async def set_grant_scopes(
    grant_id: uuid.UUID,
    body: GrantScopes,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Switch optional permissions on or off for one of your grants.

    Reading is always on while the grant is active. A permission is used only
    when the client's token also carries the matching Entra app role, so this
    switch can narrow what an operator assigned but never widen it.
    """
    grant = await db.get(IntegrationGrant, grant_id)
    if grant is None or grant.user_id != user.id:
        raise HTTPException(status_code=404, detail="Not found")
    if grant.revoked_at is not None:
        raise HTTPException(status_code=409, detail="That grant is revoked; add it again first.")
    wanted = set(READ_SCOPES)
    if body.comments_write:
        wanted.add("comments:write")
    wanted &= set(READ_SCOPES) | OPTIONAL_GRANT_SCOPES
    before = sorted(grant.scopes or [])
    grant.scopes = sorted(wanted)
    await db.commit()
    await db.refresh(grant)
    logger.info(
        "Integration grant %s scopes changed by user %s: %s -> %s",
        grant.id, user.id, before, grant.scopes,
    )
    return grant
