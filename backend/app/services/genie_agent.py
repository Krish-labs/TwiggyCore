"""Trusted Genie turn orchestration: session, persistence, graph, MCP lifecycle.

This service is the only entry point for running one conversational turn. It
validates the authenticated Genie session, decrypts the Twiggy bearer token,
loads bounded history/profile context through Phase 2 services, executes the
LangGraph agent against the official MCP client, and persists the user message,
final assistant message, and safe tool/error events exactly once.

The bearer token is held only in the per-turn MCP auth handler and is never
included in state, prompts, messages, events, logs, or return values.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from backend.app.agents.context import (
    build_initial_state,
    load_bounded_history,
    load_safe_profile,
)
from backend.app.agents.graph import (
    FALLBACK_MESSAGES,
    AgentGraphDependencies,
    build_agent_graph,
)
from backend.app.agents.policies import sanitize_tool_payload
from backend.app.agents.providers import ChatModel, ModelError, get_model_provider
from backend.app.agents.state import (
    AgentLimits,
    AgentState,
    SafeEvent,
    ToolTrace,
)
from backend.app.core.config import settings
from backend.app.services.genie_approvals import capture_preview
from backend.app.services.genie_conversations import (
    ConversationNotFoundError,
    InvalidEventError,
    append_event,
    append_message,
    get_conversation,
)
from backend.app.services.genie_crypto import GenieCryptoError
from backend.app.services.genie_mcp_client import MCPClientError, McpToolGateway
from backend.app.services.genie_sessions import (
    authenticate_genie_session,
    decrypt_session_token,
)
from backend.app.services.genie_turns import begin_tool_execution, finish_tool_execution

logger = logging.getLogger(__name__)

MAX_ASSISTANT_MESSAGE_CHARS = 8000
MAX_GRAPH_RECURSION = 80
GenieTurnStatus = Literal["completed", "approval_required", "error"]

MCP_ERROR_MESSAGES = {
    "MCP_TOOL_CONTRACT_INVALID": (
        "The ordering service is not available in the expected configuration."
    ),
    "MCP_AUTH_FAILED": (
        "Your session could not be verified by the ordering service. Please sign in again."
    ),
    "MCP_UNAVAILABLE": "I couldn't reach the ordering service right now. Please try again.",
    "TOOL_TIMEOUT": (
        "The ordering service timed out. If you were trying to change something, I can't "
        "confirm whether it completed."
    ),
    "MCP_CONFIGURATION_INVALID": "The ordering service is not configured for this environment.",
    "UNEXPECTED_TOOL_RESPONSE": "The ordering service returned an unexpected response.",
    "INVALID_TOOL_ARGUMENTS": "The ordering service rejected the requested arguments.",
}
# Explicit persistence policy for graph-produced SafeEvents: only these event
# types are stored as conversation events. Internal model/provider reasoning
# and other non-public event types are intentionally excluded.
GRAPH_EVENT_TYPES = frozenset(
    {
        "agent.completed",
        "agent.stopped",
        "agent.error",
        "tool.allowed",
        "tool.blocked",
        "tool.result",
        "order.preview",
        "approval.required",
    }
)

ERROR_STATUS_CODES = frozenset(
    {
        "MODEL_PROVIDER_UNAVAILABLE",
        "MODEL_PROVIDER_NOT_CONFIGURED",
        "MODEL_PROVIDER_AUTH_FAILED",
        "MODEL_PROVIDER_RATE_LIMITED",
        "MODEL_CONFIGURATION_INVALID",
        "MODEL_PROVIDER_REQUEST_REJECTED",
        "INVALID_MODEL_RESPONSE",
        "INVALID_MODEL_TOOL_CALL",
        "MCP_AUTH_FAILED",
        "MCP_UNAVAILABLE",
        "MCP_TOOL_CONTRACT_INVALID",
        "MCP_CONFIGURATION_INVALID",
        "TOOL_TIMEOUT",
        "TOOL_FAILURE_LIMIT",
        "UNEXPECTED_TOOL_RESPONSE",
        "INTERNAL_ERROR",
    }
)


class GenieAgentError(RuntimeError):
    """Pre-turn authentication/ownership/validation failure mapped to HTTP."""

    def __init__(self, code: str, message: str, status_code: int):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


@dataclass(frozen=True)
class GenieTurnResult:
    conversation_id: str
    message: str
    status: GenieTurnStatus
    error_code: str | None = None
    stop_reason: str | None = None
    model_calls: int = 0
    tool_calls: int = 0
    events: list[SafeEvent] = field(default_factory=list)
    tool_trace: list[ToolTrace] = field(default_factory=list)


def _status_for(error_code: str | None) -> GenieTurnStatus:
    if error_code == "APPROVAL_REQUIRED":
        return "approval_required"
    if error_code in ERROR_STATUS_CODES:
        return "error"
    return "completed"


def persist_graph_events(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    events: list[SafeEvent],
    turn_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> None:
    """Persist graph SafeEvents with their turn association.

    Only policy-approved event types are stored; anything else is dropped.
    """
    for event in events:
        if event.event_type not in GRAPH_EVENT_TYPES:
            logger.warning(
                "Genie dropped non-policy event type=%s conversation_id=%s",
                event.event_type,
                conversation_id,
            )
            continue
        payload = dict(event.payload)
        if turn_id is not None:
            payload["turn_id"] = str(turn_id)
        try:
            append_event(
                db,
                user_id=user_id,
                conversation_id=conversation_id,
                event_type=event.event_type,
                payload=payload,
                now=now,
            )
        except InvalidEventError:
            logger.warning(
                "Genie dropped unsafe event type=%s conversation_id=%s",
                event.event_type,
                conversation_id,
            )


async def run_genie_turn(
    db: Session,
    *,
    raw_session_id: str,
    conversation_id: uuid.UUID,
    user_message: str,
    mcp_url: str | None = None,
    model: ChatModel | None = None,
    limits: AgentLimits | None = None,
    gateway_factory: Callable[..., McpToolGateway] | None = None,
    turn_id: uuid.UUID | None = None,
    event_callback: Callable[[str, dict[str, Any]], None] | None = None,
    now: datetime | None = None,
) -> GenieTurnResult:
    """Execute one Genie turn for the authenticated session and conversation."""
    if not isinstance(user_message, str) or not user_message.strip():
        raise GenieAgentError("INVALID_MESSAGE", "Message must be non-empty", 422)
    cleaned_message = user_message.strip()
    if len(cleaned_message) > settings.genie_max_user_message_chars:
        raise GenieAgentError("INVALID_MESSAGE", "Message is too long", 422)

    # Phase 2 session validation: expiry, idle timeout, revocation, underlying
    # Twiggy token status, and decryption are all checked before any persistence.
    auth = authenticate_genie_session(db, raw_session_id, touch=False, verify_token=False, now=now)
    if auth is None:
        raise GenieAgentError(
            "SESSION_INVALID", "Genie session is missing, expired, or revoked", 401
        )
    try:
        token = decrypt_session_token(auth)
    except GenieCryptoError:
        raise GenieAgentError("TOKEN_DECRYPTION_FAILED", "Genie session is invalid", 401) from None
    auth = authenticate_genie_session(db, raw_session_id, touch=True, verify_token=False, now=now)
    if auth is None:
        raise GenieAgentError(
            "SESSION_INVALID", "Genie session is missing, expired, or revoked", 401
        )
    user_id = auth.user_id

    try:
        get_conversation(db, user_id=user_id, conversation_id=conversation_id)
    except ConversationNotFoundError:
        raise GenieAgentError("CONVERSATION_NOT_FOUND", "Conversation not found", 404) from None

    active_limits = (limits or AgentLimits.from_settings(settings)).normalized()
    try:
        active_model = model or get_model_provider()
    except ModelError as exc:
        return GenieTurnResult(
            conversation_id=str(conversation_id),
            message=exc.safe_message,
            status="error",
            error_code=exc.code,
        )
    history = load_bounded_history(
        db, user_id=user_id, conversation_id=conversation_id, limits=active_limits
    )
    profile = load_safe_profile(db, user_id)

    # Persist the user message exactly once, before graph execution.
    append_message(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        role="user",
        content=cleaned_message,
        now=now,
    )

    final_text: str | None = None
    error_code: str | None = None
    stop_reason: str | None = None
    model_calls = 0
    tool_calls = 0
    events: list[SafeEvent] = []
    trace: list[ToolTrace] = []
    unexpected = False

    try:
        resolved_url = mcp_url if mcp_url is not None else settings.genie_mcp_url
        factory = gateway_factory or McpToolGateway
        gateway = factory(
            mcp_url=resolved_url or "",
            bearer_token=token,
            timeout_seconds=settings.genie_mcp_timeout_seconds,
        )
        async with gateway:
            deps = AgentGraphDependencies(
                model=active_model,
                gateway=gateway,
                tools_by_name=gateway.tools,
            )
            if turn_id is not None:

                def tool_call_key(call) -> str:
                    canonical = json.dumps(
                        {"name": call.name, "arguments": call.arguments},
                        sort_keys=True,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

                def before_tool_call(call) -> None:
                    key = tool_call_key(call)
                    begin_tool_execution(db, turn_id=turn_id, call_key=key, tool_name=call.name)
                    if event_callback is not None:
                        event_callback(
                            "tool_call_started",
                            {"turn_id": str(turn_id), "tool": call.name},
                        )

                def after_tool_call(call, outcome, error):
                    key = tool_call_key(call)
                    if error is not None:
                        unknown = bool(getattr(error, "outcome_unknown", True))
                        code = getattr(error, "code", "MCP_UNAVAILABLE")
                        finish_tool_execution(
                            db,
                            turn_id=turn_id,
                            call_key=key,
                            status="OUTCOME_UNKNOWN" if unknown else "FAILED",
                            error_code=code,
                        )
                        if event_callback is not None:
                            event_callback(
                                "tool_call_failed",
                                {
                                    "turn_id": str(turn_id),
                                    "tool": call.name,
                                    "code": code,
                                    "outcome_unknown": unknown,
                                },
                            )
                        return outcome
                    safe_result = sanitize_tool_payload(
                        outcome.structured_content or {}, tool_name=call.name
                    )
                    if call.name == "preview_order" and outcome.ok:
                        safe_result = capture_preview(
                            db,
                            user_id=user_id,
                            conversation_id=conversation_id,
                            turn_id=turn_id,
                            structured_content=outcome.structured_content or {},
                            now=now,
                        )
                        outcome = outcome.model_copy(update={"structured_content": safe_result})
                        if event_callback is not None:
                            event_callback(
                                "order_preview",
                                {"turn_id": str(turn_id), "preview": safe_result},
                            )
                            event_callback(
                                "approval_required",
                                {
                                    "turn_id": str(turn_id),
                                    "pending_order_id": safe_result["pending_order_id"],
                                    "total_paise": safe_result["total_paise"],
                                    "high_value_acknowledgement_required": bool(
                                        safe_result["requires_high_value_confirmation"]
                                    ),
                                },
                            )
                    status = "SUCCEEDED" if outcome.ok else "FAILED"
                    finish_tool_execution(
                        db,
                        turn_id=turn_id,
                        call_key=key,
                        status=status,
                        safe_result=safe_result if isinstance(safe_result, dict) else None,
                        error_code=outcome.error_code,
                    )
                    if event_callback is not None:
                        event_callback(
                            "tool_call_completed" if outcome.ok else "tool_call_failed",
                            {
                                "turn_id": str(turn_id),
                                "tool": call.name,
                                "ok": bool(outcome.ok),
                                "code": outcome.error_code,
                                **(
                                    {"result": safe_result}
                                    if call.name in {"search_restaurants", "get_menu"}
                                    and isinstance(safe_result, dict)
                                    else {}
                                ),
                            },
                        )
                        if call.name in {"add_to_cart", "view_cart"} and outcome.ok:
                            event_callback(
                                "cart_updated",
                                {
                                    "turn_id": str(turn_id),
                                    "cart_id": safe_result.get("cart_id"),
                                    "item_count": safe_result.get("item_count"),
                                    "total_paise": safe_result.get("total_paise"),
                                    # This is the already-sanitized MCP result. It lets the
                                    # browser render confirmed line items without exposing a
                                    # bearer token or introducing a second cart API path.
                                    "cart": safe_result,
                                },
                            )
                    return outcome

                deps.before_tool_call = before_tool_call
                deps.after_tool_call = after_tool_call
                deps.on_event = event_callback
            graph = build_agent_graph(deps)
            initial = build_initial_state(
                conversation_id=conversation_id,
                user_id=user_id,
                user_message=cleaned_message,
                history=history,
                profile=profile,
                limits=active_limits,
            )
            raw_state = await graph.ainvoke(
                initial, config={"recursion_limit": MAX_GRAPH_RECURSION}
            )
            state = AgentState.model_validate(raw_state)
            final_text = state.final_response or FALLBACK_MESSAGES["completed"]
            error_code = state.error_code
            stop_reason = state.stop_reason
            model_calls = state.model_calls
            tool_calls = state.tool_call_count
            events = list(state.events)
            trace = list(state.tool_trace)
    except GenieAgentError:
        raise
    except MCPClientError as exc:
        logger.warning("Genie MCP failure code=%s conversation_id=%s", exc.code, conversation_id)
        final_text = MCP_ERROR_MESSAGES.get(
            exc.code, "The ordering service is unavailable right now."
        )
        error_code = exc.code
        stop_reason = "mcp_error"
        events.append(
            SafeEvent(event_type="agent.error", payload={"code": exc.code, "stage": "mcp"})
        )
    except ModelError as exc:
        logger.warning(
            "Genie model configuration failure code=%s conversation_id=%s",
            exc.code,
            conversation_id,
        )
        final_text = exc.safe_message
        error_code = exc.code
        stop_reason = "model_error"
        events.append(
            SafeEvent(event_type="agent.error", payload={"code": exc.code, "stage": "model"})
        )
    except Exception as exc:  # never expose raw exception text to the user
        logger.warning(
            "Genie turn failed unexpectedly type=%s conversation_id=%s",
            type(exc).__name__,
            conversation_id,
        )
        unexpected = True
        final_text = (
            "Something went wrong while processing that message. Nothing was changed unless "
            "the ordering service confirmed it."
        )
        error_code = "INTERNAL_ERROR"
        stop_reason = "internal_error"
        events.append(
            SafeEvent(
                event_type="agent.error",
                payload={"code": "INTERNAL_ERROR", "stage": "agent"},
            )
        )

    if not final_text or not final_text.strip():
        final_text = FALLBACK_MESSAGES["completed"]
    final_text = final_text.strip()[:MAX_ASSISTANT_MESSAGE_CHARS]

    # Provider failures are delivered as typed turn errors, not stored as ordinary
    # assistant conversation text. The SSE completion carries the safe error code.
    if error_code not in {"INVALID_MODEL_RESPONSE", "INVALID_MODEL_TOOL_CALL"} and not (
        (error_code or "").startswith("MODEL_")
    ):
        append_message(
            db,
            user_id=user_id,
            conversation_id=conversation_id,
            role="assistant",
            content=final_text,
            now=now,
        )
    persist_graph_events(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        events=events,
        turn_id=turn_id,
        now=now,
    )

    status: GenieTurnStatus = "error" if unexpected else _status_for(error_code)
    return GenieTurnResult(
        conversation_id=str(conversation_id),
        message=final_text,
        status=status,
        error_code=error_code,
        stop_reason=stop_reason,
        model_calls=model_calls,
        tool_calls=tool_calls,
        events=events,
        tool_trace=trace,
    )


def run_genie_turn_sync(
    db: Session,
    *,
    raw_session_id: str,
    conversation_id: uuid.UUID,
    user_message: str,
    **kwargs: Any,
) -> GenieTurnResult:
    """Stable synchronous test helper; Phase 4 should call ``run_genie_turn``."""
    return asyncio.run(
        run_genie_turn(
            db,
            raw_session_id=raw_session_id,
            conversation_id=conversation_id,
            user_message=user_message,
            **kwargs,
        )
    )


__all__ = [
    "GenieAgentError",
    "GenieTurnResult",
    "run_genie_turn",
    "run_genie_turn_sync",
]
