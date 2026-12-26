"""Typed, non-secret state for one Genie conversation turn.

Only information required for a single turn lives here. Bearer tokens, Genie
session identifiers, CSRF tokens, confirmation IDs and encryption material are
never part of this model or of the messages sent to a language model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

HARD_MAX_TOOL_CALLS = 8
HARD_MAX_IDENTICAL_ATTEMPTS = 2
HARD_MAX_CONSECUTIVE_FAILURES = 3
HARD_MAX_MODEL_CALLS = 8
MAX_HISTORY_MESSAGES = 50
MAX_HISTORY_CHARS = 32000
MAX_USER_MESSAGE_CHARS = 4000

StopReason = Literal[
    "completed",
    "max_model_calls",
    "tool_budget_exhausted",
    "tool_failure_limit",
    "model_error",
]


@dataclass(frozen=True)
class AgentLimits:
    """Per-turn execution limits, clamped to hard safety maximums in code."""

    max_tool_calls: int = HARD_MAX_TOOL_CALLS
    max_identical_attempts: int = HARD_MAX_IDENTICAL_ATTEMPTS
    max_consecutive_failures: int = HARD_MAX_CONSECUTIVE_FAILURES
    max_model_calls: int = 6
    history_message_limit: int = 20
    history_char_limit: int = 8000

    @classmethod
    def from_settings(cls, settings) -> AgentLimits:
        return cls(
            max_tool_calls=settings.genie_max_tool_calls_per_turn,
            max_identical_attempts=settings.genie_max_identical_tool_attempts,
            max_consecutive_failures=settings.genie_max_consecutive_tool_failures,
            max_model_calls=settings.genie_max_model_calls_per_turn,
            history_message_limit=settings.genie_history_message_limit,
            history_char_limit=settings.genie_history_char_limit,
        )

    def normalized(self) -> AgentLimits:
        return AgentLimits(
            max_tool_calls=max(1, min(int(self.max_tool_calls), HARD_MAX_TOOL_CALLS)),
            max_identical_attempts=max(
                1, min(int(self.max_identical_attempts), HARD_MAX_IDENTICAL_ATTEMPTS)
            ),
            max_consecutive_failures=max(
                1, min(int(self.max_consecutive_failures), HARD_MAX_CONSECUTIVE_FAILURES)
            ),
            max_model_calls=max(1, min(int(self.max_model_calls), HARD_MAX_MODEL_CALLS)),
            history_message_limit=max(
                1, min(int(self.history_message_limit), MAX_HISTORY_MESSAGES)
            ),
            history_char_limit=max(256, min(int(self.history_char_limit), MAX_HISTORY_CHARS)),
        )


class AgentToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Ephemeral provider protocol metadata; never passed to tool execution.
    provider_metadata: dict[str, Any] | None = None


class AgentMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: list[AgentToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


class HistoryMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str


class SafeProfile(BaseModel):
    """Safe authenticated profile context derived from the server-side profile."""

    model_config = ConfigDict(extra="forbid")

    profile_available: bool = True
    city: str | None = None
    diet: str | None = None
    allergens: list[str] = Field(default_factory=list)
    allergens_resolved: bool = True
    default_budget_paise: int | None = None
    has_address: bool = False


class ToolTrace(BaseModel):
    """Per-call execution metadata for safe events, state, and evaluation.

    ``result`` and ``arguments`` are sanitized: sensitive keys such as
    ``confirmation_id`` are removed before they reach this model.
    """

    model_config = ConfigDict(extra="forbid")

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: Literal["executed", "blocked"] = "executed"
    ok: bool = False
    error_code: str | None = None
    error_message: str | None = None
    outcome_unknown: bool = False
    result: dict[str, Any] | None = None
    duration_ms: float | None = None


class PreviewState(BaseModel):
    """Internal, non-client-visible preview status (never contains IDs)."""

    model_config = ConfigDict(extra="forbid")

    available: bool = False
    requires_high_value_confirmation: bool = False
    total_paise: int | None = None
    expires_in_seconds: int | None = None
    explicit_confirmation_required: bool = True


class SafeEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class AgentState(BaseModel):
    """State carried through the LangGraph turn.

    ``user_id`` is internal identity derived from the authenticated session and
    is never included in model prompts. Provider messages are built explicitly
    from ``history`` and ``profile`` by the context node.
    """

    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    user_id: str
    user_message: str
    history: list[HistoryMessage] = Field(default_factory=list)
    profile: SafeProfile | None = None
    messages: list[AgentMessage] = Field(default_factory=list)
    tool_trace: list[ToolTrace] = Field(default_factory=list)
    tool_call_count: int = 0
    consecutive_failures: int = 0
    attempt_counts: dict[str, int] = Field(default_factory=dict)
    model_calls: int = 0
    pending_calls: list[AgentToolCall] = Field(default_factory=list)
    # Catalog facts are ephemeral and come only from successful MCP results in
    # this turn. They are used by policy/output guards, never as credentials.
    catalog_context: Literal["search_restaurants", "get_menu", "catalog_error"] | None = None
    verified_menu_dish_ids: list[str] = Field(default_factory=list)
    cart_mutation_confirmed: bool = False
    final_response: str | None = None
    events: list[SafeEvent] = Field(default_factory=list)
    preview: PreviewState | None = None
    error_code: str | None = None
    stop_reason: StopReason | None = None
    max_tool_calls: int = HARD_MAX_TOOL_CALLS
    max_identical_attempts: int = HARD_MAX_IDENTICAL_ATTEMPTS
    max_consecutive_failures: int = HARD_MAX_CONSECUTIVE_FAILURES
    max_model_calls: int = 6
