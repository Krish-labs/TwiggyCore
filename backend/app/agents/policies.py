"""Tool policy, schema validation, and output sanitization for the Genie agent.

All tool side effects are classified from the actual MCP behavior.
Read-only tools may be retried once for identical arguments; every mutating,
sensitive, state-advancing, or high-impact operation is never retried and
identical attempts are blocked. ``place_order`` remains unavailable to the model;
only the authenticated server-side approval flow can initiate placement.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import BaseModel, ConfigDict

from backend.app.agents.state import (
    HARD_MAX_CONSECUTIVE_FAILURES,
    HARD_MAX_IDENTICAL_ATTEMPTS,
    HARD_MAX_TOOL_CALLS,
    AgentState,
    AgentToolCall,
)
from backend.app.services.text_safety import sanitize_display_text

EXACT_MCP_TOOL_NAMES: tuple[str, ...] = (
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
)

ToolClassification = Literal[
    "read_only",
    "mutating",
    "sensitive",
    "high_impact",
    "state_changing_simulation",
]


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    classification: ToolClassification
    retryable: bool
    allowed: bool = True


TOOL_POLICIES: dict[str, ToolPolicy] = {
    "search_restaurants": ToolPolicy("search_restaurants", "read_only", retryable=True),
    "get_menu": ToolPolicy("get_menu", "read_only", retryable=True),
    "add_to_cart": ToolPolicy("add_to_cart", "mutating", retryable=False),
    "view_cart": ToolPolicy("view_cart", "read_only", retryable=True),
    "preview_order": ToolPolicy("preview_order", "sensitive", retryable=False),
    # Placement belongs exclusively to the authenticated server approval flow.
    "place_order": ToolPolicy("place_order", "high_impact", retryable=False, allowed=False),
    "track_order": ToolPolicy("track_order", "state_changing_simulation", retryable=False),
    "cancel_order": ToolPolicy("cancel_order", "mutating", retryable=False),
}

FORBIDDEN_ARGUMENT_KEYS = frozenset(
    {
        "user_id",
        "session_id",
        "token",
        "access_token",
        "authorization",
        "bearer",
        "headers",
        "csrf",
        "csrf_token",
        "confirmation_id",
        "confirmation_secret",
        "password",
        "secret",
        "api_key",
        "encryption_key",
    }
)
_SENSITIVE_RESULT_KEYS = frozenset(
    {
        "confirmation_id",
        "confirmation_secret",
        "user_id",
        "address",
        "delivery_address",
        "email",
        "phone",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "bearer",
        "password",
        "secret",
        "api_key",
        "csrf",
        "csrf_token",
        "session_id",
        "session_token",
        "nonce",
        "ciphertext",
        "encryption_key",
    }
)
_SENSITIVE_KEY_PARTS = ("confirmation_id", "session_token", "ciphertext")
_DISPLAY_TEXT_KEYS = frozenset(
    {"name", "cuisine", "description", "restaurant_name", "dish_name", "city", "closure_reason"}
)
_PREVIEW_SENSITIVE_KEYS = frozenset({"confirmation_id"})

SAFE_POLICY_MESSAGES = {
    "APPROVAL_REQUIRED": (
        "Only the authenticated server approval flow can place this order. "
        "This model tool call was blocked; no order was placed."
    ),
    "TOOL_BUDGET_EXHAUSTED": (
        "I reached the tool-call limit for this turn and stopped before running that action."
    ),
    "TOOL_FAILURE_LIMIT": (
        "I stopped because the ordering service returned several consecutive errors."
    ),
    "DUPLICATE_TOOL_ATTEMPT": (
        "That action was already attempted in this turn and was not repeated."
    ),
    "INVALID_TOOL_ARGUMENTS": (
        "The requested tool arguments were invalid, so nothing was executed."
    ),
    "DISH_NOT_IN_VERIFIED_MENU": (
        "I can only add an item from a menu retrieved in this turn. Please check the menu again."
    ),
    "TOOL_NOT_ALLOWED": "That tool is not available.",
}


class PolicyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed: bool
    code: str | None = None
    message: str | None = None
    duplicate: bool = False


def canonical_tool_key(tool_name: str, arguments: dict[str, Any]) -> str:
    payload = {"tool": tool_name, "arguments": arguments}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def effective_max_tool_calls(state: AgentState) -> int:
    return max(1, min(int(state.max_tool_calls), HARD_MAX_TOOL_CALLS))


def effective_max_identical_attempts(state: AgentState) -> int:
    return max(1, min(int(state.max_identical_attempts), HARD_MAX_IDENTICAL_ATTEMPTS))


def effective_max_consecutive_failures(state: AgentState) -> int:
    return max(1, min(int(state.max_consecutive_failures), HARD_MAX_CONSECUTIVE_FAILURES))


def model_visible_tool_names() -> tuple[str, ...]:
    return tuple(
        name for name, policy in TOOL_POLICIES.items() if policy.allowed and name != "place_order"
    )


def validate_tool_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    tools_by_name: dict[str, Any],
) -> str | None:
    """Return a safe error code when arguments do not match the discovered MCP schema."""
    if not isinstance(arguments, dict):
        return "INVALID_TOOL_ARGUMENTS"
    for key in arguments:
        if not isinstance(key, str) or key in FORBIDDEN_ARGUMENT_KEYS:
            return "INVALID_TOOL_ARGUMENTS"
    tool = tools_by_name.get(tool_name)
    if tool is None:
        return "TOOL_NOT_ALLOWED"
    schema = getattr(tool, "input_schema", None)
    if not isinstance(schema, dict):
        return "INVALID_TOOL_ARGUMENTS"
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        properties = {}
    if set(arguments) - set(properties):
        return "INVALID_TOOL_ARGUMENTS"
    try:
        Draft202012Validator(schema).validate(arguments)
    except ValidationError:
        return "INVALID_TOOL_ARGUMENTS"
    except SchemaError:
        return "INVALID_TOOL_ARGUMENTS"
    return None


def evaluate_tool_call(
    state: AgentState,
    call: AgentToolCall,
    tools_by_name: dict[str, Any],
) -> PolicyDecision:
    """Evaluate one model-requested tool call against policy and limits."""
    policy = TOOL_POLICIES.get(call.name)
    if policy is None:
        return PolicyDecision(
            allowed=False,
            code="TOOL_NOT_ALLOWED",
            message=SAFE_POLICY_MESSAGES["TOOL_NOT_ALLOWED"],
        )
    if not policy.allowed or call.name == "place_order":
        return PolicyDecision(
            allowed=False,
            code="APPROVAL_REQUIRED",
            message=SAFE_POLICY_MESSAGES["APPROVAL_REQUIRED"],
        )
    if state.consecutive_failures >= effective_max_consecutive_failures(state):
        return PolicyDecision(
            allowed=False,
            code="TOOL_FAILURE_LIMIT",
            message=SAFE_POLICY_MESSAGES["TOOL_FAILURE_LIMIT"],
        )
    if state.tool_call_count >= effective_max_tool_calls(state):
        return PolicyDecision(
            allowed=False,
            code="TOOL_BUDGET_EXHAUSTED",
            message=SAFE_POLICY_MESSAGES["TOOL_BUDGET_EXHAUSTED"],
        )
    key = canonical_tool_key(call.name, call.arguments)
    prior = int(state.attempt_counts.get(key, 0))
    if prior > 0:
        retry_allowed = policy.retryable and prior < effective_max_identical_attempts(state)
        if not retry_allowed:
            return PolicyDecision(
                allowed=False,
                code="DUPLICATE_TOOL_ATTEMPT",
                message=SAFE_POLICY_MESSAGES["DUPLICATE_TOOL_ATTEMPT"],
                duplicate=True,
            )
    argument_error = validate_tool_arguments(call.name, call.arguments, tools_by_name)
    if argument_error is not None:
        return PolicyDecision(
            allowed=False,
            code=argument_error,
            message=SAFE_POLICY_MESSAGES.get(
                argument_error, SAFE_POLICY_MESSAGES["INVALID_TOOL_ARGUMENTS"]
            ),
        )
    return PolicyDecision(allowed=True)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.casefold()
    if lowered in _SENSITIVE_RESULT_KEYS:
        return True
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def sanitize_tool_payload(payload: Any, *, tool_name: str) -> Any:
    """Remove secrets/confirmation IDs and sanitize untrusted display text recursively."""
    if isinstance(payload, dict):
        cleaned: dict[str, Any] = {}
        for key, value in payload.items():
            if not isinstance(key, str):
                continue
            if _is_sensitive_key(key) or (
                tool_name == "preview_order" and key in _PREVIEW_SENSITIVE_KEYS
            ):
                continue
            if key in _DISPLAY_TEXT_KEYS and isinstance(value, str):
                cleaned[key] = sanitize_display_text(value)
            else:
                cleaned[key] = sanitize_tool_payload(value, tool_name=tool_name)
        return cleaned
    if isinstance(payload, list):
        return [sanitize_tool_payload(item, tool_name=tool_name) for item in payload]
    if isinstance(payload, str):
        # Strip control/format characters from untrusted strings while keeping
        # non-display values (IDs, statuses, timestamps) intact.
        return "".join(char for char in payload if ord(char) >= 32 and ord(char) != 127)
    return payload


def sanitized_preview_result(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a preview summary with no confirmation ID and explicit no-placement markers."""
    cleaned = sanitize_tool_payload(payload or {}, tool_name="preview_order")
    if not isinstance(cleaned, dict):
        return None
    cleaned["preview_only"] = True
    cleaned["explicit_confirmation_required"] = True
    cleaned["order_placed"] = False
    return cleaned
