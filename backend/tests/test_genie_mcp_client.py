"""Transport classification tests against the installed official MCP client."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Response
from sqlalchemy import select

from backend.app.agents.policies import EXACT_MCP_TOOL_NAMES
from backend.app.models import AuthToken
from backend.app.services.genie_mcp_client import (
    MCPAuthError,
    MCPClientError,
    McpToolGateway,
)
from backend.tests.commerce_helpers import add_user
from backend.tests.mcp_helpers import mcp_http_server


def _enter(gateway):
    async def run():
        async with gateway:
            return gateway.tools

    return asyncio.run(run())


def test_invalid_twiggy_token_is_classified_without_leaking_credentials(engine):
    from sqlalchemy.orm import sessionmaker

    with mcp_http_server(sessionmaker(bind=engine)) as base_url:
        gateway = McpToolGateway(mcp_url=f"{base_url}/mcp", bearer_token="invalid-secret-token")
        try:
            _enter(gateway)
        except MCPAuthError as exc:
            assert exc.code == "MCP_AUTH_FAILED"
            assert "invalid-secret-token" not in str(exc)
        else:
            raise AssertionError("invalid bearer token was accepted")
        assert gateway.closed


def test_official_client_gateway_discovers_exactly_eight_tools(engine, session):
    from sqlalchemy.orm import sessionmaker

    user = add_user(session)
    with mcp_http_server(sessionmaker(bind=engine)) as base_url:
        gateway = McpToolGateway(mcp_url=f"{base_url}/mcp", bearer_token=user.token)
        tools = _enter(gateway)
        assert set(tools) == set(EXACT_MCP_TOOL_NAMES)
        assert len(tools) == 8
        assert all(isinstance(tool.input_schema, dict) for tool in tools.values())
        assert gateway.closed


def test_expired_twiggy_token_is_classified_as_auth_failure(engine, session):
    from sqlalchemy.orm import sessionmaker

    user = add_user(session)
    record = session.scalar(select(AuthToken).where(AuthToken.user_id == user.user_id))
    assert record is not None
    now = datetime.now(UTC)
    record.created_at = now - timedelta(days=2)
    record.expires_at = now - timedelta(minutes=1)
    session.commit()
    with mcp_http_server(sessionmaker(bind=engine)) as base_url:
        gateway = McpToolGateway(mcp_url=f"{base_url}/mcp", bearer_token=user.token)
        try:
            _enter(gateway)
        except MCPAuthError as exc:
            assert exc.code == "MCP_AUTH_FAILED"
            assert user.token not in str(exc)
        else:
            raise AssertionError("expired bearer token was accepted")
        assert gateway.closed


def test_http_server_401_and_other_http_errors_are_distinct_and_safe(engine):
    from sqlalchemy.orm import sessionmaker

    app = FastAPI()

    @app.post("/mcp")
    async def denied():
        return Response(status_code=401, content="private auth body")

    @app.get("/mcp")
    async def denied_get():
        return Response(status_code=401, content="private auth body")

    with mcp_http_server(sessionmaker(bind=engine), app=app) as base_url:
        gateway = McpToolGateway(mcp_url=f"{base_url}/mcp", bearer_token="opaque-secret")
        try:
            _enter(gateway)
        except MCPAuthError as exc:
            assert exc.code == "MCP_AUTH_FAILED"
            assert "opaque-secret" not in str(exc)
            assert "private auth body" not in str(exc)
        else:
            raise AssertionError("HTTP 401 was not classified")
        assert gateway.closed

    error_app = FastAPI()

    @error_app.post("/mcp")
    async def unavailable():
        return Response(status_code=503, content="private upstream detail")

    with mcp_http_server(sessionmaker(bind=engine), app=error_app) as base_url:
        gateway = McpToolGateway(mcp_url=f"{base_url}/mcp", bearer_token="another-secret")
        try:
            _enter(gateway)
        except MCPClientError as exc:
            assert not isinstance(exc, MCPAuthError)
            assert exc.code == "MCP_UNAVAILABLE"
            assert "another-secret" not in str(exc)
            assert "private upstream detail" not in str(exc)
        else:
            raise AssertionError("HTTP 503 did not fail")
        assert gateway.closed


def test_mcp_server_unavailable_returns_safe_error_without_retry():
    gateway = McpToolGateway(
        mcp_url="http://127.0.0.1:1/mcp", bearer_token="secret-value", timeout_seconds=0.2
    )
    try:
        _enter(gateway)
    except MCPClientError as exc:
        assert exc.code in {"MCP_UNAVAILABLE", "TOOL_TIMEOUT"}
        assert "secret-value" not in str(exc)
    else:
        raise AssertionError("unavailable server unexpectedly connected")
    assert gateway.closed
