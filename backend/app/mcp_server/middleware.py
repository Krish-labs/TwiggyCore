"""Pure ASGI bearer-token middleware for the /mcp endpoint."""

import logging

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from backend.app.mcp_server.auth import (
    AuthenticatedUser,
    reset_current_mcp_user,
    set_current_mcp_user,
)
from backend.app.mcp_server.runtime import MCPRuntime
from backend.app.mcp_server.runtime import runtime as default_runtime
from backend.app.services.auth import authenticate_bearer_token

logger = logging.getLogger(__name__)


def _is_mcp_path(path: str) -> bool:
    return path == "/mcp" or path.startswith("/mcp/")


def _extract_bearer_token(scope) -> str | None:
    auth_values = [
        value.decode("latin-1")
        for key, value in scope.get("headers", [])
        if key.lower() == b"authorization"
    ]
    if len(auth_values) != 1:
        return None
    parts = auth_values[0].split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


class BearerAuthMiddleware:
    """Validate the existing database-backed bearer token on every /mcp request."""

    def __init__(self, app, runtime: MCPRuntime = default_runtime):
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not _is_mcp_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        raw_token = _extract_bearer_token(scope)
        if raw_token is None:
            await self._unauthorized(scope, receive, send)
            return

        try:
            user_id = await run_in_threadpool(self._resolve_user_id, raw_token)
        except Exception as exc:
            logger.error(
                "MCP authentication lookup failed due to an internal error (%s)",
                type(exc).__name__,
            )
            await self._unavailable(scope, receive, send)
            return
        if user_id is None:
            await self._unauthorized(scope, receive, send)
            return

        context_token = set_current_mcp_user(AuthenticatedUser(user_id=user_id))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_current_mcp_user(context_token)

    def _resolve_user_id(self, raw_token: str):
        with self.runtime.session_scope() as session:
            token = authenticate_bearer_token(session, raw_token)
            if token is None:
                return None
            user_id = token.user_id
            session.commit()
            return user_id

    async def _unauthorized(self, scope, receive, send):
        response = JSONResponse(
            status_code=401,
            content={"detail": "Unauthorized"},
            headers={"WWW-Authenticate": "Bearer"},
        )
        await response(scope, receive, send)

    async def _unavailable(self, scope, receive, send):
        response = JSONResponse(
            status_code=503,
            content={"detail": "Authentication unavailable"},
        )
        await response(scope, receive, send)
