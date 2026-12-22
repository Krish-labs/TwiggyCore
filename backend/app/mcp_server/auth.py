"""Authenticated identity context for MCP requests."""

import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: uuid.UUID


_current_mcp_user: ContextVar[AuthenticatedUser | None] = ContextVar(
    "twiggy_mcp_authenticated_user", default=None
)


def set_current_mcp_user(user: AuthenticatedUser) -> Token:
    return _current_mcp_user.set(user)


def reset_current_mcp_user(token: Token) -> None:
    _current_mcp_user.reset(token)


def get_current_mcp_user() -> AuthenticatedUser:
    """Return the token-derived MCP user or fail closed."""
    user = _current_mcp_user.get()
    if user is None:
        raise RuntimeError("MCP authentication context is missing")
    return user
