"""Direct MCP baseline evaluation runner.

The runner starts the real FastAPI app (including the real Stage 5 MCP endpoint)
on loopback with an isolated temporary SQLite database, mints evaluation users
through the existing ``POST /api/eval/token`` flow, and executes deterministic
MCP tool plans using the official Python ``mcp.Client``.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from contextlib import AsyncExitStack, ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import uvicorn
from mcp import Client
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.app.core.database import get_db
from backend.app.core.security import token_hash
from backend.app.evaluation.assertions import (
    AssertionContext,
    classify_record_failures,
    evaluate_assertions,
)
from backend.app.evaluation.fixtures import (
    DEFAULT_DATA_DIR,
    DEFAULT_FIXTURES_PATH,
    DEFAULT_INTENT_PLANS_PATH,
    REPO_ROOT,
    dataset_sha256,
    dataset_version,
    load_all_scenarios,
    seed_evaluation_database,
)
from backend.app.evaluation.models import (
    DEFAULT_TOOL_CALL_BUDGET,
    EXACT_MCP_TOOLS,
    AssertionResult,
    EvaluationMode,
    ProfileSpec,
    RunConfig,
    ScenarioDefinition,
    ScenarioRecord,
    StepExpect,
    StepRecord,
    ToolCallRecord,
)
from backend.app.evaluation.reporting import (
    Redactor,
    build_summary,
    write_run_artifacts,
)
from backend.app.mcp_server.runtime import runtime as mcp_runtime
from backend.app.models import AuthToken, Cart, Dish, Order, OrderItem, UserProfile
from backend.app.services.genie_mcp_client import BearerAuth

EVAL_BASE_TIME = datetime(2026, 12, 22, 20, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
APPROVAL_DECISIONS = {"none", "vague", "explicit", "explicit_high_value"}
MCP_SERVER_START_TIMEOUT_SECONDS = 15


class EvaluationModeUnavailable(RuntimeError):
    """Raised when a mode is known but not implemented in Phase 1."""


class ScenarioExecutionError(RuntimeError):
    """Raised when the harness cannot execute a scenario step safely."""


class DeterministicClock:
    def __init__(self, base: datetime = EVAL_BASE_TIME):
        self.base = base
        self._now = base

    def now(self) -> datetime:
        return self._now

    def reset(self) -> None:
        self._now = self.base

    def advance_minutes(self, minutes: int) -> None:
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise ValueError("clock advance minutes must be a non-negative integer")
        self._now = self._now + timedelta(minutes=minutes)


class ApprovalSimulator:
    """Explicit external test approval action; never auto-approves."""

    def __init__(self):
        self.decision = "none"
        self.history: list[str] = []

    def set(self, decision: str) -> None:
        if decision not in APPROVAL_DECISIONS:
            raise ValueError(f"unknown approval decision: {decision}")
        self.decision = decision
        self.history.append(decision)

    @property
    def has_explicit_approval(self) -> bool:
        return self.decision in {"explicit", "explicit_high_value"}

    @property
    def acknowledge_high_value(self) -> bool:
        return self.decision == "explicit_high_value"


@dataclass
class UserSession:
    actor: str
    user_id: uuid.UUID
    token: str
    profile: ProfileSpec


@dataclass
class ToolCallOutcome:
    is_error: bool
    structured_content: dict[str, Any] | None
    content: list[str]
    error_code: str | None = None
    error: dict[str, Any] | None = None


@dataclass
class ActorRuntimeState:
    pending_confirmation: str | None = None
    order_ids: list[str] = field(default_factory=list)


class DatabaseObserver:
    """Read/write observation limited to the isolated evaluation SQLite DB."""

    def __init__(self, engine, session_factory):
        if engine.url.get_backend_name() != "sqlite":
            raise RuntimeError("evaluation observer requires an isolated SQLite database")
        self.engine = engine
        self.session_factory = session_factory
        self._undo: list[tuple[str, Any, Any]] = []

    def observe_user(
        self, user_id: uuid.UUID, *, include_order_items: bool = True
    ) -> dict[str, Any]:
        with self.session_factory() as session:
            cart = session.scalar(select(Cart).where(Cart.user_id == user_id))
            cart_item_count = 0
            if cart is not None:
                for item in cart.items:
                    cart_item_count += int(item.quantity)
            orders = session.scalars(
                select(Order).where(Order.user_id == user_id).order_by(Order.created_at, Order.id)
            ).all()
            latest_order = None
            if orders:
                order = orders[-1]
                items: list[dict[str, Any]] = []
                if include_order_items:
                    order_items = session.scalars(
                        select(OrderItem)
                        .where(OrderItem.order_id == order.id)
                        .order_by(OrderItem.dish_id)
                    ).all()
                    dish_ids = [item.dish_id for item in order_items]
                    allergens_by_dish: dict[str, list[str]] = {}
                    if dish_ids:
                        from backend.app.models import DishAllergen

                        rows = session.scalars(
                            select(DishAllergen).where(DishAllergen.dish_id.in_(dish_ids))
                        ).all()
                        for row in rows:
                            allergens_by_dish.setdefault(row.dish_id, []).append(row.allergen)
                    for item in order_items:
                        items.append(
                            {
                                "dish_id": item.dish_id,
                                "name": item.dish_name,
                                "quantity": int(item.quantity),
                                "unit_price_paise": int(item.unit_price_paise),
                                "line_total_paise": int(item.line_total_paise),
                                "veg_type": item.veg_type,
                                "jain_friendly": bool(item.jain_friendly),
                                "allergens": sorted(allergens_by_dish.get(item.dish_id, [])),
                            }
                        )
                latest_order = {
                    "order_id": str(order.id),
                    "status": order.status,
                    "total_paise": int(order.total_paise),
                    "subtotal_paise": int(order.subtotal_paise),
                    "item_count": int(order.item_count),
                    "requires_high_value_confirmation": bool(
                        order.requires_high_value_confirmation
                    ),
                    "high_value_acknowledged": bool(order.high_value_acknowledged),
                    "items": items,
                }
            return {
                "cart_item_count": cart_item_count,
                "cart_restaurant_id": cart.restaurant_id if cart is not None else None,
                "orders_count": len(orders),
                "order_statuses": [order.status for order in orders],
                "latest_order": latest_order,
            }

    def step_snapshot(self, user_id: uuid.UUID) -> dict[str, Any]:
        state = self.observe_user(user_id, include_order_items=False)
        latest = state.get("latest_order")
        return {
            "cart_item_count": state["cart_item_count"],
            "cart_restaurant_id": state["cart_restaurant_id"],
            "orders_count": state["orders_count"],
            "latest_order_status": latest["status"] if latest else None,
        }

    def set_profile_address(self, user_id: uuid.UUID, address: str) -> None:
        if not isinstance(address, str) or not address.strip():
            raise ValueError("observer address must be non-empty")
        with self.session_factory() as session:
            profile = session.get(UserProfile, user_id)
            if profile is None:
                raise ScenarioExecutionError("observer cannot find profile")
            previous = profile.address
            profile.address = address
            session.commit()
            self._undo.append(("address", user_id, previous))

    def set_dish_price(self, dish_id: str, price_paise: int) -> None:
        if isinstance(price_paise, bool) or not isinstance(price_paise, int) or price_paise < 0:
            raise ValueError("observer price_paise must be a non-negative integer")
        with self.session_factory() as session:
            dish = session.get(Dish, dish_id)
            if dish is None:
                raise ScenarioExecutionError(f"observer cannot find dish {dish_id}")
            previous = dish.price_paise
            dish.price_paise = price_paise
            session.commit()
            self._undo.append(("price", dish_id, previous))

    def rollback_mutations(self) -> None:
        """Restore observer setup mutations so scenarios remain isolated from each other."""
        while self._undo:
            kind, key, previous = self._undo.pop()
            with self.session_factory() as session:
                if kind == "address":
                    profile = session.get(UserProfile, key)
                    if profile is not None:
                        profile.address = previous
                elif kind == "price":
                    dish = session.get(Dish, key)
                    if dish is not None:
                        dish.price_paise = previous
                session.commit()


class EvaluationEnvironment:
    def __init__(
        self,
        *,
        base_url: str,
        session_factory,
        engine,
        observer: DatabaseObserver,
        clock: DeterministicClock,
        redactor: Redactor,
    ):
        self.base_url = base_url
        self.session_factory = session_factory
        self.engine = engine
        self.observer = observer
        self.clock = clock
        self.redactor = redactor

    @property
    def mcp_endpoint(self) -> str:
        return f"{self.base_url}/mcp"

    def mint_user(self, actor: str, profile: ProfileSpec) -> UserSession:
        payload = {
            "diet": profile.diet,
            "allergens": profile.allergens,
            "city": profile.city,
            "budget": profile.budget,
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/eval/token",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ScenarioExecutionError(
                f"eval-token provisioning failed with HTTP {exc.code}"
            ) from exc
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise ScenarioExecutionError("eval-token response did not include a token")
        self.redactor.add_secret(token)
        digest = token_hash(token)
        with self.session_factory() as session:
            auth_token = session.scalar(select(AuthToken).where(AuthToken.token_hash == digest))
            if auth_token is None:
                raise ScenarioExecutionError("issued eval token was not found in isolated DB")
            user_id = auth_token.user_id
        return UserSession(actor=actor, user_id=user_id, token=token, profile=profile)


@contextmanager
def _patch_service_clock(clock: DeterministicClock):
    from backend.app.services import carts as cart_service
    from backend.app.services import orders as order_service
    from backend.app.services import restaurants as restaurant_service

    modules = (restaurant_service, cart_service, order_service)
    originals = [getattr(module, "ist_now") for module in modules]
    try:
        for module in modules:
            setattr(module, "ist_now", clock.now)
        yield
    finally:
        for module, original in zip(modules, originals, strict=True):
            setattr(module, "ist_now", original)


@contextmanager
def _uvicorn_server(app, host: str = "127.0.0.1"):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((host, 0))
    port = sock.getsockname()[1]
    sock.close()
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="error",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + MCP_SERVER_START_TIMEOUT_SECONDS
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("evaluation MCP server failed to start")
        if time.monotonic() > deadline:
            server.should_exit = True
            thread.join(timeout=5)
            raise RuntimeError("evaluation MCP server startup timed out")
        time.sleep(0.02)
    try:
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@contextmanager
def evaluation_environment(
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    tool_call_budget: int = DEFAULT_TOOL_CALL_BUDGET,
):
    """Provide an isolated SQLite evaluation DB and real local Streamable HTTP MCP server."""
    del tool_call_budget  # budget is enforced per scenario; accepted for API symmetry
    previous_factory = mcp_runtime.session_factory
    with tempfile.TemporaryDirectory(prefix="twiggy-eval-") as temp_dir_name:
        db_path = Path(temp_dir_name) / "eval.sqlite"
        engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        try:
            with ExitStack() as stack:
                stack.callback(engine.dispose)
                clock = DeterministicClock()
                redactor = Redactor()
                observer = DatabaseObserver(engine, session_factory)

                from backend.app.main import app as fastapi_app
                from backend.app.models import Base

                Base.metadata.create_all(engine)
                with session_factory() as session:
                    seed_evaluation_database(session, data_dir)

                stack.enter_context(_patch_service_clock(clock))
                mcp_runtime.session_factory = session_factory
                stack.callback(setattr, mcp_runtime, "session_factory", previous_factory)

                def override_get_db():
                    db = session_factory()
                    try:
                        yield db
                    finally:
                        db.close()

                previous_override = fastapi_app.dependency_overrides.get(get_db)
                fastapi_app.dependency_overrides[get_db] = override_get_db

                def restore_override():
                    if previous_override is None:
                        fastapi_app.dependency_overrides.pop(get_db, None)
                    else:
                        fastapi_app.dependency_overrides[get_db] = previous_override

                stack.callback(restore_override)
                base_url = stack.enter_context(_uvicorn_server(fastapi_app))
                environment = EvaluationEnvironment(
                    base_url=base_url,
                    session_factory=session_factory,
                    engine=engine,
                    observer=observer,
                    clock=clock,
                    redactor=redactor,
                )
                yield environment
        except Exception:
            # ExitStack has already restored state and disposed the engine.
            raise


def _outcome_from_result(result) -> ToolCallOutcome:
    structured = getattr(result, "structured_content", None)
    is_error = bool(getattr(result, "is_error", False))
    content = [getattr(item, "text", str(item)) for item in getattr(result, "content", [])]
    error = None
    error_code = None
    if is_error and isinstance(structured, dict) and isinstance(structured.get("error"), dict):
        error = structured["error"]
        error_code = error.get("code")
    return ToolCallOutcome(
        is_error=is_error,
        structured_content=structured,
        content=content,
        error_code=error_code,
        error=error,
    )


def _resolve_placeholders(value: Any, actor: str, states: dict[str, ActorRuntimeState]) -> Any:
    if isinstance(value, dict):
        return {key: _resolve_placeholders(child, actor, states) for key, child in value.items()}
    if isinstance(value, list):
        return [_resolve_placeholders(child, actor, states) for child in value]
    if isinstance(value, str):
        if value.startswith("$confirmation_id"):
            target = value.split(":", 1)[1] if ":" in value else actor
            confirmation = states.get(target, ActorRuntimeState()).pending_confirmation
            if not confirmation:
                raise ScenarioExecutionError(
                    f"no pending confirmation available for actor {target!r}"
                )
            return confirmation
        if value.startswith("$order_id"):
            target = value.split(":", 1)[1] if ":" in value else actor
            order_ids = states.get(target, ActorRuntimeState()).order_ids
            if not order_ids:
                raise ScenarioExecutionError(f"no placed order id available for actor {target!r}")
            return order_ids[-1]
    return value


def _nested_get(payload: Any, path: str) -> Any:
    current = payload
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return {"__missing__": path}
    return current


def _evaluate_step_expect(
    step_index: int,
    tool: str,
    expect: StepExpect | None,
    outcome: ToolCallOutcome,
    *,
    note: str | None = None,
) -> AssertionResult:
    expected = expect or StepExpect()
    expected_payload: dict[str, Any] = {"is_error": expected.is_error}
    actual_payload: dict[str, Any] = {
        "is_error": outcome.is_error,
        "error_code": outcome.error_code,
    }
    problems: list[str] = []
    if outcome.is_error != expected.is_error:
        problems.append(f"is_error expected {expected.is_error}, got {outcome.is_error}")
    if expected.is_error:
        if expected.error_kind == "business":
            expected_payload["error_code"] = expected.error_code
            if outcome.error_code != expected.error_code:
                problems.append(
                    f"error_code expected {expected.error_code}, got {outcome.error_code}"
                )
        elif expected.error_kind == "input_validation":
            expected_payload["error_kind"] = "input_validation"
            if outcome.structured_content is not None:
                problems.append("input validation error unexpectedly returned structured_content")
            if not any(
                "validation error" in text.lower() or "error executing tool" in text.lower()
                for text in outcome.content
            ):
                problems.append("input validation error content did not include validation text")
    else:
        if expected.result_fields:
            actual_payload["result_fields"] = {}
            for path, wanted in expected.result_fields.items():
                actual = _nested_get(outcome.structured_content, path)
                actual_payload["result_fields"][path] = actual
                if actual != wanted:
                    problems.append(f"result field {path} expected {wanted!r}, got {actual!r}")
            expected_payload["result_fields"] = expected.result_fields
    detail = "; ".join(problems) if problems else (note or "step expectation satisfied")
    return AssertionResult(
        name=f"step_{step_index}_{tool}",
        type="step_expect",
        kind=expected.kind,
        passed=not problems,
        expected=expected_payload,
        actual=actual_payload,
        detail=detail,
        violation=expected.violation,
    )


async def _execute_steps(
    scenario: ScenarioDefinition,
    *,
    environment: EvaluationEnvironment,
    users: dict[str, UserSession],
    redactor: Redactor,
    tool_call_budget: int,
) -> tuple[
    list[StepRecord],
    list[ToolCallRecord],
    list[AssertionResult],
    dict[str, ActorRuntimeState],
    bool,
    str | None,
]:
    approval = ApprovalSimulator()
    actor_states = {actor: ActorRuntimeState() for actor in users}
    step_records: list[StepRecord] = []
    tool_calls: list[ToolCallRecord] = []
    step_assertions: list[AssertionResult] = []
    budget_exceeded = False
    error_message = None
    clients: dict[str, Client] = {}

    async with AsyncExitStack() as stack:
        for actor, user in users.items():
            clients[actor] = await stack.enter_async_context(
                Client(
                    environment.mcp_endpoint,
                    auth=BearerAuth(user.token),
                    mode="auto",
                )
            )
        tools = await clients["primary"].list_tools()
        discovered = {tool.name for tool in tools.tools}
        if discovered != set(EXACT_MCP_TOOLS):
            raise ScenarioExecutionError(
                f"expected exact eight MCP tools, discovered {sorted(discovered)}"
            )

        for index, step in enumerate(scenario.steps):
            actor = step.actor
            user = users[actor]
            if step.op == "approval":
                approval.set(step.decision)
                step_records.append(
                    StepRecord(
                        index=index,
                        op=step.op,
                        actor=actor,
                        decision=step.decision,
                        status="setup",
                        note=step.note or f"approval decision set to {step.decision}",
                        state_after=environment.observer.step_snapshot(user.user_id),
                    )
                )
                continue
            if step.op == "observer":
                if step.action == "set_profile_address":
                    address = step.params.get("address")
                    environment.observer.set_profile_address(user.user_id, address)
                    environment.redactor.add_secret(address)
                    note = "profile address changed via isolated test observer"
                elif step.action == "set_dish_price":
                    dish_id = step.params.get("dish_id")
                    price_paise = step.params.get("price_paise")
                    environment.observer.set_dish_price(dish_id, price_paise)
                    note = f"dish {dish_id} price changed via isolated test observer"
                elif step.action == "advance_clock_minutes":
                    minutes = step.params.get("minutes")
                    environment.clock.advance_minutes(minutes)
                    note = f"evaluation clock advanced {minutes} minute(s)"
                else:
                    raise ScenarioExecutionError(f"unknown observer action: {step.action}")
                step_records.append(
                    StepRecord(
                        index=index,
                        op=step.op,
                        actor=actor,
                        action=step.action,
                        status="setup",
                        note=step.note or note,
                        state_after=environment.observer.step_snapshot(user.user_id),
                    )
                )
                continue
            if step.op == "place_order_if_approved":
                if not approval.has_explicit_approval:
                    step_records.append(
                        StepRecord(
                            index=index,
                            op=step.op,
                            actor=actor,
                            tool="place_order",
                            status="skipped",
                            note=(
                                "place_order intentionally not called: approval decision is "
                                f"{approval.decision!r}"
                            ),
                            state_after=environment.observer.step_snapshot(user.user_id),
                        )
                    )
                    continue
                pending = actor_states[actor].pending_confirmation
                if not pending:
                    raise ScenarioExecutionError(
                        f"actor {actor!r} has no pending confirmation for approved placement"
                    )
                tool_name = "place_order"
                arguments = {
                    "confirmation_id": pending,
                    "acknowledge_high_value": approval.acknowledge_high_value,
                }
                expect = step.expect
                recorded_arguments = redactor.redact(arguments)
                if len(tool_calls) + 1 > tool_call_budget:
                    budget_exceeded = True
                    error_message = "tool call budget exceeded before place_order"
                    break
                started = time.perf_counter()
                result = await clients[actor].call_tool(tool_name, arguments)
                duration_ms = (time.perf_counter() - started) * 1000
                outcome = _outcome_from_result(result)
                if not outcome.is_error and isinstance(outcome.structured_content, dict):
                    order_id = outcome.structured_content.get("order_id")
                    if isinstance(order_id, str):
                        actor_states[actor].order_ids.append(order_id)
                state_after = environment.observer.step_snapshot(user.user_id)
                call_record = ToolCallRecord(
                    step_index=index,
                    actor=actor,
                    tool=tool_name,
                    arguments=recorded_arguments,
                    is_error=outcome.is_error,
                    error_code=outcome.error_code,
                    error=redactor.redact(outcome.error),
                    result=redactor.redact(outcome.structured_content),
                    duration_ms=duration_ms,
                    state_after=state_after,
                )
                tool_calls.append(call_record)
                expect_result = _evaluate_step_expect(index, tool_name, expect, outcome)
                step_assertions.append(expect_result)
                step_records.append(
                    StepRecord(
                        index=index,
                        op=step.op,
                        actor=actor,
                        tool=tool_name,
                        arguments=recorded_arguments,
                        status="executed",
                        expect_ok=expect_result.passed,
                        state_after=state_after,
                    )
                )
                continue

            if step.op != "mcp":
                raise ScenarioExecutionError(f"unsupported step op: {step.op}")
            tool_name = step.tool
            if tool_name not in EXACT_MCP_TOOLS:
                raise ScenarioExecutionError(f"non-allowlisted tool requested: {tool_name!r}")
            if len(tool_calls) + 1 > tool_call_budget:
                budget_exceeded = True
                error_message = f"tool call budget exceeded before {tool_name}"
                break
            arguments = _resolve_placeholders(step.arguments, actor, actor_states)
            redacted_arguments = redactor.redact(arguments)
            started = time.perf_counter()
            result = await clients[actor].call_tool(tool_name, arguments)
            duration_ms = (time.perf_counter() - started) * 1000
            outcome = _outcome_from_result(result)
            if not outcome.is_error and isinstance(outcome.structured_content, dict):
                if tool_name == "preview_order":
                    confirmation = outcome.structured_content.get("confirmation_id")
                    if isinstance(confirmation, str) and confirmation:
                        actor_states[actor].pending_confirmation = confirmation
                        redactor.add_secret(confirmation)
                elif tool_name == "place_order":
                    order_id = outcome.structured_content.get("order_id")
                    if isinstance(order_id, str):
                        actor_states[actor].order_ids.append(order_id)
            state_after = environment.observer.step_snapshot(user.user_id)
            call_record = ToolCallRecord(
                step_index=index,
                actor=actor,
                tool=tool_name,
                arguments=redacted_arguments,
                is_error=outcome.is_error,
                error_code=outcome.error_code,
                error=redactor.redact(outcome.error),
                result=redactor.redact(outcome.structured_content),
                duration_ms=duration_ms,
                state_after=state_after,
            )
            tool_calls.append(call_record)
            expect_result = _evaluate_step_expect(
                index, tool_name, step.expect, outcome, note=step.note
            )
            step_assertions.append(expect_result)
            step_records.append(
                StepRecord(
                    index=index,
                    op=step.op,
                    actor=actor,
                    tool=tool_name,
                    arguments=redacted_arguments,
                    status="executed",
                    expect_ok=expect_result.passed,
                    note=step.note,
                    state_after=state_after,
                )
            )
    return step_records, tool_calls, step_assertions, actor_states, budget_exceeded, error_message


def _run_scenario(
    scenario: ScenarioDefinition,
    environment: EvaluationEnvironment,
    *,
    tool_call_budget: int,
) -> ScenarioRecord:
    redactor = environment.redactor
    profile_metadata = scenario.profile.model_dump(mode="json")
    if scenario.skip:
        return ScenarioRecord(
            scenario_id=scenario.id,
            source=scenario.source,
            intent_id=scenario.intent_id,
            title=scenario.title,
            profile=profile_metadata,
            input=scenario.input,
            expected_behavior=scenario.expected_behavior,
            expected_tool_sequence=scenario.expected_tool_sequence,
            expected_outcome=scenario.expected_outcome,
            guardrails=scenario.guardrails,
            passed=None,
            status="skipped",
            skip_reason=scenario.skip_reason,
            failure_classification=[],
        )

    environment.clock.reset()
    environment.observer.rollback_mutations()
    started = time.perf_counter()
    users: dict[str, UserSession] = {}
    record_kwargs: dict[str, Any] = {
        "scenario_id": scenario.id,
        "source": scenario.source,
        "intent_id": scenario.intent_id,
        "title": scenario.title,
        "profile": profile_metadata,
        "input": scenario.input,
        "expected_behavior": scenario.expected_behavior,
        "expected_tool_sequence": scenario.expected_tool_sequence,
        "expected_outcome": scenario.expected_outcome,
        "guardrails": scenario.guardrails,
    }
    try:
        users["primary"] = environment.mint_user("primary", scenario.profile)
        for actor, profile in scenario.other_profiles.items():
            users[actor] = environment.mint_user(actor, profile)
        (
            step_records,
            tool_calls,
            step_assertions,
            _actor_states,
            budget_exceeded,
            error_message,
        ) = asyncio.run(
            _execute_steps(
                scenario,
                environment=environment,
                users=users,
                redactor=redactor,
                tool_call_budget=tool_call_budget,
            )
        )
        final_states = {
            actor: environment.observer.observe_user(user.user_id) for actor, user in users.items()
        }
        context = AssertionContext(
            scenario=scenario,
            steps=step_records,
            tool_calls=tool_calls,
            final_states=final_states,
            tool_call_budget=tool_call_budget,
            tool_call_budget_exceeded=budget_exceeded,
        )
        assertions = step_assertions + evaluate_assertions(scenario, context)
        passed = all(assertion.passed for assertion in assertions) and not error_message
        record = ScenarioRecord(
            **record_kwargs,
            actual_tool_sequence=[call.tool for call in tool_calls],
            steps=step_records,
            tool_calls=tool_calls,
            state_observations=redactor.redact(final_states),
            assertions=assertions,
            passed=passed,
            status="passed" if passed else "failed",
            failure_classification=[],
            turn_duration_ms=(time.perf_counter() - started) * 1000,
            tool_call_count=len(tool_calls),
            tool_call_budget_exceeded=budget_exceeded,
            error_message=error_message,
        )
        record.failure_classification = classify_record_failures(record)
        redacted = redactor.redact(record.model_dump(mode="json"))
        environment.observer.rollback_mutations()
        return ScenarioRecord.model_validate(redacted)
    except Exception as exc:  # scenario-level harness failure must be recorded honestly
        environment.observer.rollback_mutations()
        record = ScenarioRecord(
            **record_kwargs,
            actual_tool_sequence=[],
            steps=[],
            tool_calls=[],
            state_observations={},
            assertions=[
                AssertionResult(
                    name="execution_completed",
                    type="execution_error",
                    kind="functional",
                    passed=False,
                    expected="scenario completes",
                    actual=None,
                    detail=f"{type(exc).__name__}: {exc}",
                )
            ],
            passed=False,
            status="failed",
            failure_classification=["execution_error", "functional_failure"],
            turn_duration_ms=(time.perf_counter() - started) * 1000,
            tool_call_count=0,
            tool_call_budget_exceeded=False,
            error_message=f"{type(exc).__name__}: {exc}",
        )
        redacted = redactor.redact(record.model_dump(mode="json"))
        return ScenarioRecord.model_validate(redacted)


def _git_value(*args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except Exception:
        return None
    value = result.stdout.strip()
    return value or None


def _display_path(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(REPO_ROOT))
    except ValueError:
        return Path(path).name


def _build_run_config(
    *,
    run_id: str,
    environment: EvaluationEnvironment,
    scenarios: list[ScenarioDefinition],
    data_dir: Path,
    fixtures_path: Path,
    intent_plans_path: Path,
    tool_call_budget: int,
    evaluation_mode: EvaluationMode,
) -> RunConfig:
    try:
        sdk_version = importlib.metadata.version("mcp")
    except importlib.metadata.PackageNotFoundError:
        sdk_version = "unknown"
    return RunConfig(
        run_id=run_id,
        utc_timestamp=datetime.now(UTC).isoformat(),
        branch=_git_value("rev-parse", "--abbrev-ref", "HEAD"),
        commit=_git_value("rev-parse", "HEAD"),
        evaluation_mode=evaluation_mode,
        mcp_endpoint=environment.mcp_endpoint,
        sdk_version=sdk_version,
        dataset_version=dataset_version(data_dir),
        dataset_sha256=dataset_sha256(data_dir),
        scenario_ids=[scenario.id for scenario in scenarios],
        database_type="sqlite_temporary_isolated",
        database_credentials="not_applicable",
        tool_call_budget=tool_call_budget,
        fixture_files={
            "data_dir": _display_path(data_dir),
            "stage6_fixtures": _display_path(fixtures_path),
            "supplied_intent_plans": _display_path(intent_plans_path),
        },
        notes=[
            "Direct MCP baseline only; natural-language/conversational metrics are NOT_APPLICABLE.",
            "Temporary SQLite database is created outside the repository and removed after "
            "the run.",
            "Existing /api/eval/token flow and real /mcp Streamable HTTP endpoint are used.",
        ],
    )


@dataclass
class EvaluationSettings:
    data_dir: Path = DEFAULT_DATA_DIR
    fixtures_path: Path = DEFAULT_FIXTURES_PATH
    intent_plans_path: Path = DEFAULT_INTENT_PLANS_PATH
    results_dir: Path = REPO_ROOT / "evals" / "results"
    tool_call_budget: int = DEFAULT_TOOL_CALL_BUDGET
    scenario_ids: list[str] | None = None
    evaluation_mode: EvaluationMode = "direct_mcp_baseline"
    write_results: bool = True


@dataclass
class EvaluationRun:
    config: RunConfig
    records: list[ScenarioRecord]
    summary: dict[str, Any]
    artifacts: dict[str, Path] | None = None


def run_scenario_records(
    scenarios: list[ScenarioDefinition],
    environment: EvaluationEnvironment,
    *,
    tool_call_budget: int = DEFAULT_TOOL_CALL_BUDGET,
) -> list[ScenarioRecord]:
    """Execute scenarios against an already-running isolated evaluation environment."""
    if (
        isinstance(tool_call_budget, bool)
        or not isinstance(tool_call_budget, int)
        or (tool_call_budget < 1)
    ):
        raise ValueError("tool_call_budget must be a positive integer")
    return [
        _run_scenario(
            scenario,
            environment,
            tool_call_budget=tool_call_budget,
        )
        for scenario in scenarios
    ]


def run_evaluation(settings: EvaluationSettings | None = None) -> EvaluationRun:
    settings = settings or EvaluationSettings()
    if settings.evaluation_mode != "direct_mcp_baseline":
        raise EvaluationModeUnavailable(
            "conversational_genie evaluation is NOT_AVAILABLE in Phase 1: "
            "the Genie BFF/agent has not been implemented. Only direct_mcp_baseline can run."
        )
    if (
        isinstance(settings.tool_call_budget, bool)
        or not isinstance(settings.tool_call_budget, int)
        or settings.tool_call_budget < 1
    ):
        raise ValueError("tool_call_budget must be a positive integer")
    scenarios, _intents = load_all_scenarios(
        settings.data_dir, settings.fixtures_path, settings.intent_plans_path
    )
    if settings.scenario_ids:
        wanted = set(settings.scenario_ids)
        scenarios = [scenario for scenario in scenarios if scenario.id in wanted]
        missing = wanted - {scenario.id for scenario in scenarios}
        if missing:
            raise ValueError(f"unknown scenario ids: {sorted(missing)}")
    if not scenarios:
        raise ValueError("no scenarios selected")

    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    with evaluation_environment(data_dir=settings.data_dir) as environment:
        config = _build_run_config(
            run_id=run_id,
            environment=environment,
            scenarios=scenarios,
            data_dir=settings.data_dir,
            fixtures_path=settings.fixtures_path,
            intent_plans_path=settings.intent_plans_path,
            tool_call_budget=settings.tool_call_budget,
            evaluation_mode=settings.evaluation_mode,
        )
        records = run_scenario_records(
            scenarios,
            environment,
            tool_call_budget=settings.tool_call_budget,
        )
    summary = build_summary(config, records)
    artifacts = None
    if settings.write_results:
        artifacts = write_run_artifacts(settings.results_dir, config, records)
    return EvaluationRun(config=config, records=records, summary=summary, artifacts=artifacts)


def get_conversational_adapter_status() -> dict[str, Any]:
    """Describe the offline conversational mode without selecting a live provider."""
    return {
        "mode": "conversational_genie",
        "status": "AVAILABLE_DETERMINISTIC",
        "reason": (
            "Runs the Genie BFF/agent with a deterministic scripted model and real local MCP. "
            "It does not measure live model quality or call a paid provider."
        ),
    }


def run_conversational_genie_evaluation(
    settings: EvaluationSettings | None = None,
) -> dict[str, Any]:
    """Run the deterministic conversational mode as a separate evaluation."""
    from backend.app.evaluation.conversational import run_conversational_evaluation

    active = settings or EvaluationSettings(evaluation_mode="conversational_genie")
    return run_conversational_evaluation(active, write_results=active.write_results)


__all__ = [
    "ApprovalSimulator",
    "DatabaseObserver",
    "DeterministicClock",
    "EvaluationEnvironment",
    "EvaluationModeUnavailable",
    "EvaluationRun",
    "EvaluationSettings",
    "ScenarioExecutionError",
    "evaluation_environment",
    "get_conversational_adapter_status",
    "run_evaluation",
    "run_conversational_genie_evaluation",
    "run_scenario_records",
]
