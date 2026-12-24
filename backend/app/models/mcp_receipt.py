"""Receipts for MCP calls that change something (design 15.6).

One row per (grant, idempotency key), written in the same transaction as the
change. A retry with the same key and the same arguments gets the stored
result instead of making the change twice; the same key with different
arguments is refused. Holds IDs, revisions, and hashes, never manuscript text.

Credentials-adjacent and per install: never exported, cleared by a restore
(portable.LOCAL), and pruned after RETENTION_DAYS.
"""

from __future__ import annotations

import uuid

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import BaseModel

RETENTION_DAYS = 30


class McpReceipt(BaseModel):
    __tablename__ = "mcp_receipts"
    __table_args__ = (
        UniqueConstraint("grant_id", "idempotency_key", name="uq_mcp_receipts_grant_key"),
    )

    grant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("integration_grants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    tool: Mapped[str] = mapped_column(String(50), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)
