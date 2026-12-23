"""Explicit, bounded LangGraph StateGraph for one Genie conversation turn.

Logical flow:
``Build Agent State -> LLM Node -> Tool Policy -> MCP Tool Execution -> LLM Node
-> Final Response``. Context loading is performed before graph invocation by the
trusted agent service; the graph itself never reads or writes the database."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph

from backend.app.agents.policies import (
    SAFE_POLICY_MESSAGES,
    canonical_tool_key,
    effective_max_consecutive_failures,
    effective_max_tool_calls,
    evaluate_tool_call,
    model_visible_tool_names,
    sanitize_tool_payload,
    sanitized_preview_result,
)
from backend.app.agents.prompts import build_initial_messages
from backend.app.agents.providers import (
    ChatModel,
    ModelError,
    ModelToolSpec,
    ModelTurn,
)
from backend.app.agents.state import (
    HARD_MAX_MODEL_CALLS,
    AgentMessage,
    AgentState,
    AgentToolCall,
    PreviewState,
    SafeEvent,
    ToolTrace,
)
from backend.app.services.genie_mcp_client import (
    MCPClientError,
    McpToolGateway,
    ToolCallOutcome,
)

logger = logging.getLogger(__name__)
MAX_STREAMED_ASSISTANT_CHARS = 8_000

FALLBACK_MESSAGES = {
    "completed": "I don't have a response for that request.",
    "max_model_calls": (
        "I reached the step limit for this turn, so I stopped. Please ask again or "
        "narrow your request."
    ),
    "tool_budget_exhausted": (
        "I reached the tool-call limit for this turn, so I stopped. Please ask again to continue."
    ),
    "tool_failure_limit": (
        "I stopped because the ordering service returned several errors in a row. "
        "I can't confirm that the last action succeeded."
    ),
    "model_error": (
        "I couldn't reach the language model provider right now. Please try again later."
    ),
}
STOP_ERROR_CODES = {
    "max_model_calls": "MAX_MODEL_CALLS",
    "tool_budget_exhausted": "TOOL_BUDGET_EXHAUSTED",
    "tool_failure_limit": "TOOL_FAILURE_LIMIT",
    "model_error": "MODEL_PROVIDER_UNAVAILABLE",
}


@dataclass
class AgentGraphDependencies:
    model: ChatModel
    gateway: McpToolGateway | Any
    tools_by_name: dict[str, Any]
    before_tool_call: Any | None = None
    after_tool_call: Any | None = None
    on_event: Any | None = None

    def model_tool_specs(self) -> list[ModelToolSpec]:
        specs: list[ModelToolSpec] = []
        for name in model_visible_tool_names():
            tool = self.tools_by_name.get(name)
            if tool is None:
                continue
            specs.append(
                ModelToolSpec(
                    name=name,
                    description=getattr(tool, "description", "") or "",
                    input_schema=getattr(tool, "input_schema", {}) or {},
                )
            )
        return specs


def _safe_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _model_call_limit(state: AgentState) -> int:
    return max(1, min(int(state.max_model_calls), HARD_MAX_MODEL_CALLS))


def _cap_clarifying_questions(response: str) -> str:
    """Keep an over-eager model from asking more than one question in a turn."""
    first = response.find("?")
    if first < 0:
        return response
    if response.find("?", first + 1) < 0:
        return response
    return response[: first + 1]


def build_agent_graph(deps: AgentGraphDependencies):
    """Compile the Phase 3 agent graph with explicit conditional transitions."""

    def build_state_node(state: AgentState) -> dict[str, Any]:
        messages = build_initial_messages(state.history, state.user_message, state.profile)
        return {"messages": messages}

    async def llm_node(state: AgentState) -> dict[str, Any]:
        if state.model_calls >= _model_call_limit(state):
            return {"stop_reason": "max_model_calls"}
        tools = deps.model_tool_specs()
        try:
            turn: ModelTurn | None = None
            streamed_chars = 0
            stream = getattr(deps.model, "generate_stream", None)
            if callable(stream):
                async for item in stream(messages=state.messages, tools=tools):
                    if item.delta and deps.on_event is not None:
                        remaining = MAX_STREAMED_ASSISTANT_CHARS - streamed_chars
                        if remaining <= 0:
                            continue
                        delta = item.delta[:remaining]
                        streamed_chars += len(delta)
                        deps.on_event(
                            "assistant_delta",
                            {"conversation_id": state.conversation_id, "delta": delta},
                        )
                    if item.turn is not None:
                        turn = item.turn
            else:
                turn = await deps.model.generate(messages=state.messages, tools=tools)
                if turn.content and deps.on_event is not None:
                    deps.on_event(
                        "assistant_delta",
                        {
                            "conversation_id": state.conversation_id,
                            "delta": turn.content[:MAX_STREAMED_ASSISTANT_CHARS],
                        },
                    )
            if turn is None:
                raise ModelError("The language model returned an incomplete stream.")
        except ModelError as exc:
            logger.warning(
                "Genie model error code=%s conversation_id=%s",
                exc.code,
                state.conversation_id,
            )
            event = SafeEvent(
                event_type="agent.error", payload={"code": exc.code, "stage": "model"}
            )
            return {
                "model_calls": state.model_calls + 1,
                "final_response": exc.safe_message,
                "stop_reason": "model_error",
                "error_code": exc.code,
                "events": [*state.events, event],
            }
        except Exception as exc:
            logger.warning(
                "Genie unexpected model error type=%s conversation_id=%s",
                type(exc).__name__,
                state.conversation_id,
            )
            event = SafeEvent(
                event_type="agent.error",
                payload={"code": "MODEL_PROVIDER_UNAVAILABLE", "stage": "model"},
            )
            return {
                "model_calls": state.model_calls + 1,
                "final_response": FALLBACK_MESSAGES["model_error"],
                "stop_reason": "model_error",
                "error_code": "MODEL_PROVIDER_UNAVAILABLE",
                "events": [*state.events, event],
            }

        model_calls = state.model_calls + 1
        if turn.tool_calls:
            transcript_calls: list[AgentToolCall] = []
            for call in turn.tool_calls:
                cleaned_args = sanitize_tool_payload(call.arguments, tool_name=call.name)
                transcript_calls.append(
                    AgentToolCall(
                        id=call.id,
                        name=call.name,
                        arguments=cleaned_args if isinstance(cleaned_args, dict) else {},
                    )
                )
            assistant = AgentMessage(
                role="assistant",
                content=turn.content or "",
                tool_calls=transcript_calls,
            )
            return {
                "model_calls": model_calls,
                "messages": [*state.messages, assistant],
                "pending_calls": list(turn.tool_calls),
            }
        final = (turn.content or "").strip() or FALLBACK_MESSAGES["completed"]
        assistant = AgentMessage(role="assistant", content=final)
        return {
            "model_calls": model_calls,
            "messages": [*state.messages, assistant],
            "pending_calls": [],
            "final_response": final,
            "stop_reason": "completed",
        }

    def tool_policy_node(state: AgentState) -> dict[str, Any]:
        projected = state.model_copy(deep=True)
        messages = list(state.messages)
        events = list(state.events)
        trace = list(state.tool_trace)
        allowed: list[AgentToolCall] = []
        error_code = state.error_code
        for call in state.pending_calls:
            decision = evaluate_tool_call(projected, call, deps.tools_by_name)
            if decision.allowed:
                allowed.append(call)
                key = canonical_tool_key(call.name, call.arguments)
                projected.tool_call_count += 1
                projected.attempt_counts[key] = int(projected.attempt_counts.get(key, 0)) + 1
                events.append(
                    SafeEvent(
                        event_type="tool.allowed",
                        payload={"tool": call.name, "status": "allowed"},
                    )
                )
                continue
            code = decision.code or "TOOL_NOT_ALLOWED"
            message = decision.message or SAFE_POLICY_MESSAGES["TOOL_NOT_ALLOWED"]
            messages.append(
                AgentMessage(
                    role="tool",
                    tool_call_id=call.id,
                    name=call.name,
                    content=_safe_json({"ok": False, "error": {"code": code, "message": message}}),
                )
            )
            sanitized_args = sanitize_tool_payload(call.arguments, tool_name=call.name)
            trace.append(
                ToolTrace(
                    tool=call.name,
                    arguments=sanitized_args if isinstance(sanitized_args, dict) else {},
                    status="blocked",
                    ok=False,
                    error_code=code,
                    error_message=message,
                )
            )
            events.append(
                SafeEvent(
                    event_type="tool.blocked",
                    payload={"tool": call.name, "code": code, "status": "blocked"},
                )
            )
            if code == "APPROVAL_REQUIRED":
                error_code = "APPROVAL_REQUIRED"
                events.append(
                    SafeEvent(
                        event_type="approval.required",
                        payload={
                            "tool": call.name,
                            "preview_available": bool(state.preview and state.preview.available),
                        },
                    )
                )
        return {
            "messages": messages,
            "pending_calls": allowed,
            "events": events,
            "tool_trace": trace,
            "error_code": error_code,
        }

    async def tool_execute_node(state: AgentState) -> dict[str, Any]:
        messages = list(state.messages)
        events = list(state.events)
        trace = list(state.tool_trace)
        tool_call_count = state.tool_call_count
        consecutive_failures = state.consecutive_failures
        attempt_counts = dict(state.attempt_counts)
        preview = state.preview
        error_code = state.error_code
        stop_reason = state.stop_reason
        max_calls = effective_max_tool_calls(state)
        max_failures = effective_max_consecutive_failures(state)

        executed_ids: set[str] = set()
        for call in state.pending_calls:
            if tool_call_count >= max_calls or consecutive_failures >= max_failures:
                break
            key = canonical_tool_key(call.name, call.arguments)
            attempt_counts[key] = int(attempt_counts.get(key, 0)) + 1
            tool_call_count += 1
            sanitized_args = sanitize_tool_payload(call.arguments, tool_name=call.name)
            sanitized_args = sanitized_args if isinstance(sanitized_args, dict) else {}
            if deps.before_tool_call is not None:
                deps.before_tool_call(call)
            try:
                outcome: ToolCallOutcome = await deps.gateway.call_tool(call.name, call.arguments)
            except MCPClientError as exc:
                if deps.after_tool_call is not None:
                    deps.after_tool_call(call, None, exc)
                consecutive_failures += 1
                message = exc.safe_message
                messages.append(
                    AgentMessage(
                        role="tool",
                        tool_call_id=call.id,
                        name=call.name,
                        content=_safe_json(
                            {
                                "ok": False,
                                "error": {
                                    "code": exc.code,
                                    "message": message,
                                    "outcome_unknown": bool(exc.outcome_unknown),
                                },
                            }
                        ),
                    )
                )
                trace.append(
                    ToolTrace(
                        tool=call.name,
                        arguments=sanitized_args,
                        status="executed",
                        ok=False,
                        error_code=exc.code,
                        error_message=message,
                        outcome_unknown=bool(exc.outcome_unknown),
                    )
                )
                events.append(
                    SafeEvent(
                        event_type="tool.result",
                        payload={
                            "tool": call.name,
                            "ok": False,
                            "code": exc.code,
                            "outcome_unknown": bool(exc.outcome_unknown),
                        },
                    )
                )
                executed_ids.add(call.id)
                continue
            except Exception as exc:  # defensive: never expose raw exception details
                if deps.after_tool_call is not None:
                    deps.after_tool_call(call, None, exc)
                logger.warning(
                    "Genie unexpected tool error type=%s conversation_id=%s",
                    type(exc).__name__,
                    state.conversation_id,
                )
                consecutive_failures += 1
                code = "MCP_UNAVAILABLE"
                message = "The ordering service returned an unexpected error."
                messages.append(
                    AgentMessage(
                        role="tool",
                        tool_call_id=call.id,
                        name=call.name,
                        content=_safe_json(
                            {"ok": False, "error": {"code": code, "message": message}}
                        ),
                    )
                )
                trace.append(
                    ToolTrace(
                        tool=call.name,
                        arguments=sanitized_args,
                        status="executed",
                        ok=False,
                        error_code=code,
                        error_message=message,
                        outcome_unknown=True,
                    )
                )
                events.append(
                    SafeEvent(
                        event_type="tool.result",
                        payload={
                            "tool": call.name,
                            "ok": False,
                            "code": code,
                            "outcome_unknown": True,
                        },
                    )
                )
                executed_ids.add(call.id)
                continue

            if deps.after_tool_call is not None:
                outcome = deps.after_tool_call(call, outcome, None) or outcome

            duration = round(float(outcome.duration_ms), 3)
            if not outcome.ok:
                consecutive_failures += 1
                code = outcome.error_code or "TOOL_ERROR"
                message = outcome.error_message or "The ordering service returned an error."
                message = "".join(char for char in message if ord(char) >= 32)
                messages.append(
                    AgentMessage(
                        role="tool",
                        tool_call_id=call.id,
                        name=call.name,
                        content=_safe_json(
                            {
                                "ok": False,
                                "error": {
                                    "code": code,
                                    "message": message,
                                    "outcome_unknown": bool(outcome.outcome_unknown),
                                },
                            }
                        ),
                    )
                )
                trace.append(
                    ToolTrace(
                        tool=call.name,
                        arguments=sanitized_args,
                        status="executed",
                        ok=False,
                        error_code=code,
                        error_message=message,
                        outcome_unknown=bool(outcome.outcome_unknown),
                        duration_ms=duration,
                    )
                )
                events.append(
                    SafeEvent(
                        event_type="tool.result",
                        payload={
                            "tool": call.name,
                            "ok": False,
                            "code": code,
                            "duration_ms": duration,
                            "outcome_unknown": bool(outcome.outcome_unknown),
                        },
                    )
                )
                executed_ids.add(call.id)
                continue

            consecutive_failures = 0
            if call.name == "preview_order":
                sanitized_result = sanitized_preview_result(outcome.structured_content) or {}
                requires_high_value = bool(sanitized_result.get("requires_high_value_confirmation"))
                total = sanitized_result.get("total_paise")
                expires = sanitized_result.get("expires_in_seconds")
                preview = PreviewState(
                    available=True,
                    requires_high_value_confirmation=requires_high_value,
                    total_paise=(
                        int(total)
                        if isinstance(total, int) and not isinstance(total, bool)
                        else None
                    ),
                    expires_in_seconds=(
                        int(expires)
                        if isinstance(expires, int) and not isinstance(expires, bool)
                        else None
                    ),
                )
                events.append(
                    SafeEvent(
                        event_type="order.preview",
                        payload={
                            "requires_high_value_confirmation": requires_high_value,
                            "total_paise": preview.total_paise,
                            "explicit_confirmation_required": True,
                            "order_placed": False,
                        },
                    )
                )
            else:
                cleaned = sanitize_tool_payload(
                    outcome.structured_content or {}, tool_name=call.name
                )
                sanitized_result = cleaned if isinstance(cleaned, dict) else {}
            messages.append(
                AgentMessage(
                    role="tool",
                    tool_call_id=call.id,
                    name=call.name,
                    content=_safe_json({"ok": True, "data": sanitized_result}),
                )
            )
            trace.append(
                ToolTrace(
                    tool=call.name,
                    arguments=sanitized_args,
                    status="executed",
                    ok=True,
                    result=sanitized_result,
                    duration_ms=duration,
                )
            )
            events.append(
                SafeEvent(
                    event_type="tool.result",
                    payload={"tool": call.name, "ok": True, "duration_ms": duration},
                )
            )
            executed_ids.add(call.id)

        # Any pending calls that could not run due to a hard limit get an explicit
        # tool result so the model transcript stays complete and honest.
        for call in state.pending_calls:
            if call.id in executed_ids:
                continue
            if consecutive_failures >= max_failures:
                code = "TOOL_FAILURE_LIMIT"
                message = SAFE_POLICY_MESSAGES["TOOL_FAILURE_LIMIT"]
                stop_reason = "tool_failure_limit"
            elif tool_call_count >= max_calls:
                code = "TOOL_BUDGET_EXHAUSTED"
                message = SAFE_POLICY_MESSAGES["TOOL_BUDGET_EXHAUSTED"]
                stop_reason = "tool_budget_exhausted"
            else:
                code = "TOOL_NOT_ALLOWED"
                message = SAFE_POLICY_MESSAGES["TOOL_NOT_ALLOWED"]
            messages.append(
                AgentMessage(
                    role="tool",
                    tool_call_id=call.id,
                    name=call.name,
                    content=_safe_json({"ok": False, "error": {"code": code, "message": message}}),
                )
            )
            sanitized_args = sanitize_tool_payload(call.arguments, tool_name=call.name)
            trace.append(
                ToolTrace(
                    tool=call.name,
                    arguments=sanitized_args if isinstance(sanitized_args, dict) else {},
                    status="blocked",
                    ok=False,
                    error_code=code,
                    error_message=message,
                )
            )
            events.append(
                SafeEvent(
                    event_type="tool.blocked",
                    payload={"tool": call.name, "code": code, "status": "blocked"},
                )
            )

        if stop_reason is None:
            if consecutive_failures >= max_failures:
                stop_reason = "tool_failure_limit"
            elif tool_call_count >= max_calls:
                stop_reason = "tool_budget_exhausted"

        update: dict[str, Any] = {
            "messages": messages,
            "events": events,
            "tool_trace": trace,
            "pending_calls": [],
            "tool_call_count": tool_call_count,
            "consecutive_failures": consecutive_failures,
            "attempt_counts": attempt_counts,
            "preview": preview,
            "error_code": error_code,
        }
        if stop_reason is not None:
            update["stop_reason"] = stop_reason
        return update

    def finalize_node(state: AgentState) -> dict[str, Any]:
        events = list(state.events)
        messages = list(state.messages)
        error_code = state.error_code
        if state.final_response:
            response = state.final_response
            stop_reason = state.stop_reason or "completed"
        else:
            stop_reason = state.stop_reason
            if stop_reason is None:
                if state.consecutive_failures >= effective_max_consecutive_failures(state):
                    stop_reason = "tool_failure_limit"
                elif state.tool_call_count >= effective_max_tool_calls(state):
                    stop_reason = "tool_budget_exhausted"
                elif state.model_calls >= _model_call_limit(state):
                    stop_reason = "max_model_calls"
                else:
                    stop_reason = "completed"
            response = FALLBACK_MESSAGES.get(stop_reason, FALLBACK_MESSAGES["completed"])
            messages.append(AgentMessage(role="assistant", content=response))
            events.append(SafeEvent(event_type="agent.stopped", payload={"reason": stop_reason}))
        response = _cap_clarifying_questions(response)
        if error_code is None and stop_reason in STOP_ERROR_CODES:
            error_code = STOP_ERROR_CODES[stop_reason]
        events.append(
            SafeEvent(
                event_type="agent.completed",
                payload={
                    "model_calls": state.model_calls,
                    "tool_calls": state.tool_call_count,
                    "stop_reason": stop_reason,
                },
            )
        )
        return {
            "messages": messages,
            "events": events,
            "final_response": response,
            "stop_reason": stop_reason,
            "error_code": error_code,
        }

    def after_llm(state: AgentState) -> str:
        if state.final_response is not None:
            return "finalize"
        if state.pending_calls:
            return "tool_policy"
        return "finalize"

    def after_policy(state: AgentState) -> str:
        if state.pending_calls:
            return "tool_execute"
        if state.model_calls >= _model_call_limit(state):
            return "finalize"
        return "llm"

    def after_execute(state: AgentState) -> str:
        if state.stop_reason in {"tool_budget_exhausted", "tool_failure_limit"}:
            return "finalize"
        if state.model_calls >= _model_call_limit(state):
            return "finalize"
        return "llm"

    graph = StateGraph(AgentState)
    graph.add_node("build_state", build_state_node)
    graph.add_node("llm", llm_node)
    graph.add_node("tool_policy", tool_policy_node)
    graph.add_node("tool_execute", tool_execute_node)
    graph.add_node("finalize", finalize_node)
    graph.add_edge(START, "build_state")
    graph.add_edge("build_state", "llm")
    graph.add_conditional_edges(
        "llm",
        after_llm,
        {"tool_policy": "tool_policy", "finalize": "finalize"},
    )
    graph.add_conditional_edges(
        "tool_policy",
        after_policy,
        {"tool_execute": "tool_execute", "llm": "llm", "finalize": "finalize"},
    )
    graph.add_conditional_edges(
        "tool_execute",
        after_execute,
        {"llm": "llm", "finalize": "finalize"},
    )
    graph.add_edge("finalize", END)
    return graph.compile()


__all__ = ["AgentGraphDependencies", "FALLBACK_MESSAGES", "build_agent_graph"]
