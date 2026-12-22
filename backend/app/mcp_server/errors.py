"""Centralized MCP error mapping and safe structured error results."""

import logging

from mcp.types import CallToolResult, TextContent

from backend.app.services.errors import CommerceError

logger = logging.getLogger(__name__)

INTERNAL_ERROR_CODE = "INTERNAL_ERROR"
INTERNAL_ERROR_MESSAGE = "Internal server error"


def structured_tool_error(code: str, message: str, details: dict | None = None) -> CallToolResult:
    error_details = details or {}
    return CallToolResult(
        content=[TextContent(type="text", text=f"{code}: {message}")],
        structured_content={
            "error": {
                "code": code,
                "message": message,
                "details": error_details,
            }
        },
        is_error=True,
    )


def map_commerce_error(exc: CommerceError) -> CallToolResult:
    if exc.status_code >= 500:
        logger.error("MCP tool internal domain error code=%s", exc.code)
        return structured_tool_error(INTERNAL_ERROR_CODE, INTERNAL_ERROR_MESSAGE)
    return structured_tool_error(exc.code, exc.message, exc.details)


def internal_error_result(tool_name: str, exc: Exception | None = None) -> CallToolResult:
    if exc is not None:
        logger.error(
            "MCP tool %s failed unexpectedly (%s)",
            tool_name,
            type(exc).__name__,
        )
    else:
        logger.error("MCP tool %s failed unexpectedly", tool_name)
    return structured_tool_error(INTERNAL_ERROR_CODE, INTERNAL_ERROR_MESSAGE)
