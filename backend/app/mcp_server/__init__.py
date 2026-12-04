"""MCP endpoint for external AI clients. See docs/mcp-design.md and server.py.

install() is the only entry point: it does nothing unless TYPECAST_MCP_ENABLED=1,
so an install without the optional ``mcp`` dependency still starts.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI

from app.mcp_server.config import MCPConfigError, MCPSettings, load_settings, validate

logger = logging.getLogger("typecast.mcp")

__all__ = ["MCPConfigError", "MCPSettings", "install", "load_settings"]


def install(app: FastAPI, settings: MCPSettings, auth_mode: str, session_factory) -> None:
    """Add /mcp to ``app`` when enabled. Call before the SPA fallback is mounted."""
    app.state.mcp_server = None
    app.state.mcp_settings = settings
    if not settings.enabled:
        logger.debug("MCP disabled")
        return
    validate(settings, auth_mode)
    from app.mcp_server.server import build

    server, routes = build(settings, session_factory)
    app.router.routes.extend(routes)
    app.state.mcp_server = server
