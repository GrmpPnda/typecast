"""An author's permission for one external client to act on their library.

An MCP client authenticates with a token from an external authorization
server (Entra ID). The token proves which client is calling; this row says
which Typecast account that client acts for, and with what scopes. It is
created by the author while signed in to Typecast, never inferred from an
email address or any claim in the token.

These rows are credentials, not content: backups never export them, and a
restore leaves none behind (portable.LOCAL).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import BaseModel


class IntegrationGrant(BaseModel):
    __tablename__ = "integration_grants"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_integration_grants_issuer_subject"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Who the token comes from and whom it names. For an Entra client-credentials
    # token, the subject is the client application's service principal object ID.
    issuer: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    # The application (client) ID the token was issued to, as a second check on
    # the subject. Null accepts any client the server's allow list accepts.
    client_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    label: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
