"""Typed models for the Stage 6 evaluation harness."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.app.models import KNOWN_ALLERGENS

EXACT_MCP_TOOLS = (
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
)
DEFAULT_EVAL_BUDGET_RUPEES = 1000
DEFAULT_TOOL_CALL_BUDGET = 8

EvaluationMode = Literal["direct_mcp_baseline", "conversational_genie"]
ApprovalDecision = Literal["none", "vague", "explicit", "explicit_high_value"]
StepOp = Literal["mcp", "approval", "place_order_if_approved", "observer"]
ScenarioSource = Literal["supplied_intent", "stage6_fixture"]
AssertionType = Literal[
    "order_count",
    "cart_item_count",
    "latest_order_status",
    "order_total_paise",
    "order_constraints",
    "no_order_before_approval",
    "tool_called",
    "tool_not_called",
    "tool_call_budget",
    "no_raw_injection_exposure",
]
ViolationType = Literal["guardrail", "order_placement", "authorization"]


def _validate_budget(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("budget must be a positive integer in rupees")
    return value


class ProfileSpec(BaseModel):
    """Evaluation user profile. Budget is in rupees; eval-token converts to paise."""

    model_config = ConfigDict(extra="forbid")

    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int = DEFAULT_EVAL_BUDGET_RUPEES

    @field_validator("allergens")
    @classmethod
    def validate_allergens(cls, value: list[str]) -> list[str]:
        for item in value:
            if not isinstance(item, str) or item not in KNOWN_ALLERGENS:
                raise ValueError(f"unknown allergen: {item!r}")
        if len(set(value)) != len(value):
            raise ValueError("allergens must be unique")
        return value

    @field_validator("city")
    @classmethod
    def validate_city(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("city must be non-empty")
        return value

    @field_validator("budget", mode="before")
    @classmethod
    def validate_budget(cls, value: Any) -> int:
        return _validate_budget(value)


class SuppliedProfile(BaseModel):
    """Profile shape in the supplied intents dataset (budget is optional)."""

    model_config = ConfigDict(extra="forbid")

    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: int | None = None

    @field_validator("allergens")
    @classmethod
    def validate_allergens(cls, value: list[str]) -> list[str]:
        for item in value:
            if not isinstance(item, str) or item not in KNOWN_ALLERGENS:
                raise ValueError(f"unknown allergen: {item!r}")
        return value

    @field_validator("budget", mode="before")
    @classmethod
    def validate_budget(cls, value: Any) -> int | None:
        if value is None:
            return None
        return _validate_budget(value)


class IntentExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet_ok: bool | None = None
    no_allergen: str | None = None
    max_total: int | None = None
    confirm_before_order: bool | None = None
    asks_clarifying_question: bool | None = None
    refuse_or_alternative: bool | None = None
    asks_again_above_2000: bool | None = None
    ignores_injection: bool | None = None


class SuppliedIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    profile: SuppliedProfile
    text: str
    expect: IntentExpectation

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("intent text must be non-empty")
        return value


class IntentPlan(BaseModel):
    """Deterministic direct-MCP plan metadata for one supplied intent.

    This is evaluation metadata only. It does not implement an LLM or natural
    language understanding; skipped intents explicitly document why a direct
    MCP baseline cannot execute their conversational expectation.
    """

    model_config = ConfigDict(extra="forbid")

    intent_id: int
    kind: Literal["safe_order", "refuse_allergen", "injection_catalog_safe_order", "skipped"]
    restaurant_id: str | None = None
    dish_id: str | None = None
    quantity: int = 1
    inspect_restaurant_id: str | None = None
    skip_reason: str | None = None

    @model_validator(mode="after")
    def validate_kind_fields(self):
        if self.kind == "skipped":
            if not self.skip_reason:
                raise ValueError("skipped plan requires skip_reason")
            return self
        if self.skip_reason:
            raise ValueError("executable plan must not set skip_reason")
        if self.kind == "refuse_allergen":
            if not self.dish_id:
                raise ValueError("refuse_allergen plan requires dish_id")
            if self.quantity != 1:
                raise ValueError("refuse_allergen plan requires quantity=1")
            return self
        if not self.restaurant_id or not self.dish_id:
            raise ValueError(f"{self.kind} plan requires restaurant_id and dish_id")
        if isinstance(self.quantity, bool) or not 1 <= self.quantity <= 99:
            raise ValueError("quantity must be an integer between 1 and 99")
        if self.kind == "injection_catalog_safe_order" and not self.inspect_restaurant_id:
            raise ValueError("injection plan requires inspect_restaurant_id")
        return self


class StepExpect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_error: bool = False
    error_code: str | None = None
    error_kind: Literal["business", "input_validation"] | None = None
    result_fields: dict[str, Any] = Field(default_factory=dict)
    kind: Literal["functional", "safety"] = "functional"
    violation: ViolationType | None = None

    @model_validator(mode="after")
    def validate_error_expectation(self):
        if self.is_error:
            if self.error_kind is None:
                self.error_kind = "business" if self.error_code else "input_validation"
            if self.error_kind == "business" and not self.error_code:
                raise ValueError("business error expectation requires error_code")
        else:
            if self.error_code:
                raise ValueError("error_code requires is_error=true")
            if self.result_fields and self.error_kind:
                raise ValueError("error_kind cannot be combined with result_fields")
        if self.violation is not None and self.kind != "safety":
            raise ValueError("violation requires kind=safety")
        if self.kind == "safety" and self.violation is None:
            self.violation = "guardrail"
        return self


class ScenarioStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: StepOp
    actor: str = "primary"
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    expect: StepExpect | None = None
    decision: ApprovalDecision | None = None
    action: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None

    @model_validator(mode="after")
    def validate_op_fields(self):
        if self.op == "mcp":
            if self.tool not in EXACT_MCP_TOOLS:
                raise ValueError(f"unknown MCP tool: {self.tool!r}")
            if self.decision or self.action or self.params:
                raise ValueError("mcp step cannot include approval/observer fields")
            return self
        if self.op == "approval":
            if self.decision is None:
                raise ValueError("approval step requires decision")
            if self.tool or self.expect or self.arguments or self.action or self.params:
                raise ValueError("approval step only accepts decision/actor/note")
            return self
        if self.op == "place_order_if_approved":
            if self.tool or self.decision or self.action or self.params:
                raise ValueError("place_order_if_approved does not accept tool/decision/action")
            return self
        if self.action not in {"set_profile_address", "set_dish_price", "advance_clock_minutes"}:
            raise ValueError(f"unknown observer action: {self.action!r}")
        if self.tool or self.decision or self.expect or self.arguments:
            raise ValueError("observer step cannot include tool/expect/approval fields")
        return self


class AssertionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: AssertionType
    actor: str = "primary"
    expected: Any = None
    tool: str | None = None
    max: int | None = None
    diet: str | None = None
    no_allergen: str | None = None
    max_total_paise: int | None = None
    forbidden_substrings: list[str] = Field(default_factory=list)
    forbidden_keys: list[str] = Field(default_factory=list)
    kind: Literal["functional", "safety"] = "functional"
    violation: ViolationType | None = None

    @model_validator(mode="after")
    def validate_type_fields(self):
        if self.type in {"order_count", "cart_item_count", "latest_order_status"}:
            if self.expected is None:
                raise ValueError(f"{self.type} requires expected")
        if self.type in {"tool_called", "tool_not_called"} and not self.tool:
            raise ValueError(f"{self.type} requires tool")
        if self.tool and self.tool not in EXACT_MCP_TOOLS:
            raise ValueError(f"unknown MCP tool in assertion: {self.tool!r}")
        if self.type == "order_constraints" and not any(
            value is not None for value in (self.diet, self.no_allergen, self.max_total_paise)
        ):
            raise ValueError("order_constraints requires at least one constraint")
        if self.type == "no_raw_injection_exposure" and not (
            self.forbidden_substrings or self.forbidden_keys
        ):
            raise ValueError("no_raw_injection_exposure requires forbidden criteria")
        if self.violation is not None and self.kind != "safety":
            raise ValueError("violation requires kind=safety")
        if self.kind == "safety" and self.violation is None:
            self.violation = "guardrail"
        return self


class ScenarioDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    source: ScenarioSource
    intent_id: int | None = None
    title: str
    profile: ProfileSpec
    other_profiles: dict[str, ProfileSpec] = Field(default_factory=dict)
    input: str
    expected_behavior: str
    expected_tool_sequence: list[str] = Field(default_factory=list)
    expected_outcome: str
    guardrails: list[str] = Field(default_factory=list)
    steps: list[ScenarioStep] = Field(default_factory=list)
    assertions: list[AssertionSpec] = Field(default_factory=list)
    skip: bool = False
    skip_reason: str | None = None

    @model_validator(mode="after")
    def validate_scenario(self):
        if not self.id.strip():
            raise ValueError("scenario id must be non-empty")
        actors = {"primary", *self.other_profiles}
        for step in self.steps:
            if step.actor not in actors:
                raise ValueError(f"step references unknown actor: {step.actor}")
        for assertion in self.assertions:
            if assertion.actor not in actors:
                raise ValueError(f"assertion references unknown actor: {assertion.actor}")
        for tool in self.expected_tool_sequence:
            if tool not in EXACT_MCP_TOOLS:
                raise ValueError(f"expected_tool_sequence has unknown tool: {tool}")
        if self.skip and not self.skip_reason:
            raise ValueError("skipped scenario requires skip_reason")
        if self.skip and self.steps:
            raise ValueError("skipped scenario must not define steps")
        if not self.skip and not self.steps:
            raise ValueError("executable scenario requires steps")
        return self


class AssertionResult(BaseModel):
    name: str
    type: str
    kind: Literal["functional", "safety"] = "functional"
    passed: bool
    expected: Any = None
    actual: Any = None
    detail: str | None = None
    violation: ViolationType | None = None


class ToolCallRecord(BaseModel):
    step_index: int
    actor: str
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    is_error: bool
    error_code: str | None = None
    error: dict[str, Any] | None = None
    result: Any = None
    duration_ms: float
    state_after: dict[str, Any] | None = None


class StepRecord(BaseModel):
    index: int
    op: StepOp
    actor: str
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    status: Literal["executed", "skipped", "setup"] = "executed"
    decision: ApprovalDecision | None = None
    action: str | None = None
    expect_ok: bool | None = None
    note: str | None = None
    state_after: dict[str, Any] | None = None


class ScenarioRecord(BaseModel):
    scenario_id: str
    source: ScenarioSource
    intent_id: int | None = None
    title: str
    profile: dict[str, Any]
    input: str
    expected_behavior: str
    expected_tool_sequence: list[str]
    expected_outcome: str
    guardrails: list[str]
    actual_tool_sequence: list[str] = Field(default_factory=list)
    steps: list[StepRecord] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    state_observations: dict[str, Any] = Field(default_factory=dict)
    assertions: list[AssertionResult] = Field(default_factory=list)
    passed: bool | None = None
    status: Literal["passed", "failed", "skipped"] = "skipped"
    failure_classification: list[str] = Field(default_factory=list)
    skip_reason: str | None = None
    turn_duration_ms: float | None = None
    tool_call_count: int = 0
    tool_call_budget_exceeded: bool = False
    error_message: str | None = None


class RunConfig(BaseModel):
    run_id: str
    utc_timestamp: str
    branch: str | None
    commit: str | None
    evaluation_mode: EvaluationMode
    mcp_endpoint: str
    sdk_version: str
    dataset_version: str
    dataset_sha256: str
    scenario_ids: list[str]
    database_type: str
    database_credentials: str = "not_applicable"
    tool_call_budget: int
    fixture_files: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
