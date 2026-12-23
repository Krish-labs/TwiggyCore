"""Official Python MCP client adapter used by the Genie agent.

Each conversation turn opens its own official ``mcp.Client`` over Streamable
HTTP with a bearer auth handler created from the decrypted Twiggy token of the
authenticated Genie session. The client and transport are always closed at the
end of the turn. Tokens are never stored in tool arguments, state, messages,
events, logs, or exception messages.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import urlparse

import httpx2
from mcp import Client
from mcp.shared.exceptions import RequestTimeoutError
from pydantic import BaseModel, ConfigDict, Field

from backend.app.agents.policies import EXACT_MCP_TOOL_NAMES

logger = logging.getLogger(__name__)


class MCPClientError(RuntimeError):
    """Safe MCP client failure with a stable code and user-safe message."""

    code = "MCP_UNAVAILABLE"
    safe_message = "The ordering service is unavailable right now."

    def __init__(
        self,
        safe_message: str | None = None,
        *,
        code: str | None = None,
        outcome_unknown: bool = False,
    ):
        self.safe_message = safe_message or self.safe_message
        if code:
            self.code = code
        self.outcome_unknown = outcome_unknown
        super().__init__(self.safe_message)


class MCPAuthError(MCPClientError):
    code = "MCP_AUTH_FAILED"
    safe_message = (
        "Your session could not be verified by the ordering service. Please sign in again."
    )


class MCPContractError(MCPClientError):
    code = "MCP_TOOL_CONTRACT_INVALID"
    safe_message = "The ordering service is not available in the expected configuration."


class MCPTimeoutError(MCPClientError):
    code = "TOOL_TIMEOUT"
    safe_message = "The ordering service timed out."
    outcome_unknown = True

    def __init__(self, safe_message: str | None = None, *, outcome_unknown: bool = True):
        super().__init__(safe_message, outcome_unknown=outcome_unknown)


class BearerAuth(httpx2.Auth):
    """Attach the user's bearer token only as an HTTP Authorization header."""

    def __init__(self, token: str):
        self._token = token
        self.last_status_code: int | None = None

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self._token}"
        yield request

    async def async_auth_flow(self, request):
        """Capture HTTP status before the MCP SDK maps it to a JSON-RPC error.

        MCP 2.4.0 converts non-2xx HTTP responses into generic ``MCPError``
        objects, losing the status code. httpx's auth flow is the one supported
        response hook available to this client and gives us the actual response
        without inspecting exception text or logging headers.
        """
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        self.last_status_code = response.status_code

    def __repr__(self) -> str:  # never expose token material
        return "BearerAuth([REDACTED])"


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None


class ToolCallOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    ok: bool
    is_error: bool
    structured_content: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    content: list[str] = Field(default_factory=list)
    outcome_unknown: bool = False
    duration_ms: float = 0.0


def _iter_exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        for attr in ("__cause__", "__context__"):
            child = getattr(current, attr, None)
            if isinstance(child, BaseException):
                stack.append(child)


def _http_status(exc: BaseException) -> int | None:
    for item in _iter_exception_chain(exc):
        status = getattr(item, "status_code", None)
        if isinstance(status, int) and not isinstance(status, bool):
            return status
        response = getattr(item, "response", None)
        status = getattr(response, "status_code", None) if response is not None else None
        if isinstance(status, int) and not isinstance(status, bool):
            return status
    return None


def _is_timeout(exc: BaseException) -> bool:
    for item in _iter_exception_chain(exc):
        if isinstance(item, (TimeoutError, httpx2.TimeoutException, RequestTimeoutError)):
            return True
    return False


def _classify_transport_error(
    exc: BaseException, *, phase: str, status: int | None = None
) -> MCPClientError:
    status = status if status is not None else _http_status(exc)
    if status in {401, 403}:
        return MCPAuthError()
    if _is_timeout(exc):
        if phase == "discover":
            return MCPClientError("The ordering service did not respond in time.")
        return MCPTimeoutError()
    return MCPClientError()


class McpToolGateway:
    """One-turn official MCP client with exact tool discovery and schema capture."""

    def __init__(
        self,
        *,
        mcp_url: str,
        bearer_token: str,
        timeout_seconds: float = 30.0,
        client_factory: Callable[[str, httpx2.Auth, float], Any] | None = None,
    ):
        if not isinstance(mcp_url, str) or not mcp_url.strip():
            raise MCPClientError(
                "The ordering service URL is not configured.",
                code="MCP_CONFIGURATION_INVALID",
            )
        parsed = urlparse(mcp_url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise MCPClientError(
                "The ordering service URL is not configured correctly.",
                code="MCP_CONFIGURATION_INVALID",
            )
        if not isinstance(bearer_token, str) or not bearer_token.strip():
            raise MCPAuthError()
        self._url = mcp_url.strip()
        self._auth = BearerAuth(bearer_token.strip())
        self._timeout = float(timeout_seconds)
        if self._timeout <= 0:
            raise MCPClientError(
                "The ordering service timeout is not configured correctly.",
                code="MCP_CONFIGURATION_INVALID",
            )
        self._client_factory = client_factory
        self._client = None
        self._tools: dict[str, ToolDefinition] | None = None
        self._entered = False
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def tools(self) -> dict[str, ToolDefinition]:
        if self._tools is None:
            raise MCPClientError(code="MCP_UNAVAILABLE")
        return dict(self._tools)

    def _new_client(self):
        if self._client_factory is not None:
            return self._client_factory(self._url, self._auth, self._timeout)
        return Client(
            self._url,
            auth=self._auth,
            mode="auto",
            read_timeout_seconds=self._timeout,
        )

    async def __aenter__(self) -> McpToolGateway:
        client = self._new_client()
        self._client = client
        self._entered = False
        try:
            await client.__aenter__()
            self._entered = True
            self._closed = False
            await self._discover()
        except BaseException as exc:
            await self._close_client(exc)
            if isinstance(exc, Exception):
                raise _classify_transport_error(
                    exc, phase="discover", status=self._auth.last_status_code
                ) from None
            raise
        return self

    async def __aexit__(self, exc_type, exc, exc_tb) -> None:
        await self._close_client(exc)

    async def _close_client(self, exc: BaseException | None = None) -> None:
        client, self._client = self._client, None
        self._tools = None
        was_entered = self._entered
        self._entered = False
        try:
            if client is not None and was_entered:
                await client.__aexit__(
                    type(exc) if exc is not None else None,
                    exc,
                    exc.__traceback__ if exc is not None else None,
                )
        except Exception as close_exc:  # cleanup must not leak raw transport details
            logger.warning("Genie MCP client cleanup failed (%s)", type(close_exc).__name__)
        finally:
            self._closed = True

    async def _discover(self) -> None:
        client = self._client
        if client is None:
            raise MCPClientError(code="MCP_UNAVAILABLE")
        try:
            self._auth.last_status_code = None
            result = await client.list_tools()
        except Exception as exc:
            raise _classify_transport_error(
                exc, phase="discover", status=self._auth.last_status_code
            ) from None
        raw_tools = list(getattr(result, "tools", []) or [])
        names = [getattr(tool, "name", None) for tool in raw_tools]
        if (
            len(names) != len(EXACT_MCP_TOOL_NAMES)
            or set(names) != set(EXACT_MCP_TOOL_NAMES)
            or len(set(names)) != len(names)
        ):
            raise MCPContractError()
        discovered: dict[str, ToolDefinition] = {}
        for tool in raw_tools:
            input_schema = getattr(tool, "input_schema", None)
            output_schema = getattr(tool, "output_schema", None)
            if not isinstance(input_schema, dict):
                raise MCPContractError()
            discovered[tool.name] = ToolDefinition(
                name=tool.name,
                description=getattr(tool, "description", "") or "",
                input_schema=input_schema,
                output_schema=output_schema if isinstance(output_schema, dict) else None,
            )
        self._tools = discovered

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolCallOutcome:
        client = self._client
        if client is None:
            raise MCPClientError(code="MCP_UNAVAILABLE")
        if self._tools is None or name not in self._tools:
            raise MCPContractError()
        started = time.perf_counter()
        try:
            self._auth.last_status_code = None
            result = await client.call_tool(name, arguments)
        except Exception as exc:
            classified = _classify_transport_error(
                exc, phase="call", status=self._auth.last_status_code
            )
            if isinstance(classified, MCPTimeoutError):
                raise classified from None
            raise MCPClientError(
                classified.safe_message,
                code=classified.code,
                outcome_unknown=True,
            ) from None
        duration_ms = (time.perf_counter() - started) * 1000
        structured = getattr(result, "structured_content", None)
        is_error = bool(getattr(result, "is_error", False))
        content = [getattr(item, "text", str(item)) for item in getattr(result, "content", [])]
        if not is_error and structured is None:
            raise MCPClientError(
                "The ordering service returned an unexpected response.",
                code="UNEXPECTED_TOOL_RESPONSE",
                outcome_unknown=True,
            )
        if not is_error and not isinstance(structured, dict):
            raise MCPClientError(
                "The ordering service returned an unexpected response.",
                code="UNEXPECTED_TOOL_RESPONSE",
                outcome_unknown=True,
            )
        error_code = None
        error_message = None
        if is_error:
            if isinstance(structured, dict) and isinstance(structured.get("error"), dict):
                raw_error = structured["error"]
                raw_code = raw_error.get("code")
                raw_message = raw_error.get("message")
                error_code = raw_code if isinstance(raw_code, str) and raw_code else "TOOL_ERROR"
                error_message = (
                    raw_message[:300]
                    if isinstance(raw_message, str) and raw_message
                    else "The ordering service returned an error."
                )
            elif structured is None:
                joined = " ".join(content).casefold()
                if "validation error" in joined or "invalid" in joined:
                    error_code = "INVALID_TOOL_ARGUMENTS"
                    error_message = "The requested tool arguments were rejected."
                else:
                    error_code = "TOOL_ERROR"
                    error_message = "The ordering service returned an error."
            else:
                error_code = "TOOL_ERROR"
                error_message = "The ordering service returned an error."
        return ToolCallOutcome(
            tool=name,
            ok=not is_error,
            is_error=is_error,
            structured_content=structured if isinstance(structured, dict) else None,
            error_code=error_code,
            error_message=error_message,
            content=content,
            outcome_unknown=False,
            duration_ms=duration_ms,
        )


__all__ = [
    "BearerAuth",
    "MCPAuthError",
    "MCPClientError",
    "MCPContractError",
    "MCPTimeoutError",
    "McpToolGateway",
    "ToolCallOutcome",
    "ToolDefinition",
]
