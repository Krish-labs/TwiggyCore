"""Shared execution/error boundary for MCP tool handlers."""

from collections.abc import Callable

from backend.app.mcp_server.auth import get_current_mcp_user
from backend.app.mcp_server.errors import internal_error_result, map_commerce_error
from backend.app.mcp_server.runtime import runtime
from backend.app.services.errors import CommerceError


def execute_tool(tool_name: str, operation: Callable, output_model):
    """Resolve token identity, run one short-lived session, validate typed output."""
    try:
        user_id = get_current_mcp_user().user_id
        with runtime.session_scope() as session:
            raw_result = operation(session, user_id)
        return output_model.model_validate(raw_result)
    except CommerceError as exc:
        return map_commerce_error(exc)
    except Exception as exc:
        return internal_error_result(tool_name, exc)
