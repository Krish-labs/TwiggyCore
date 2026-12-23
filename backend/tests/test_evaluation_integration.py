from pathlib import Path

import pytest
from sqlalchemy import select

from backend.app.evaluation.fixtures import load_all_scenarios
from backend.app.evaluation.models import (
    AssertionSpec,
    ProfileSpec,
    ScenarioDefinition,
    ScenarioStep,
    StepExpect,
)
from backend.app.evaluation.runner import (
    evaluation_environment,
    run_scenario_records,
)
from backend.app.mcp_server.runtime import runtime as mcp_runtime
from backend.app.models import Dish


@pytest.fixture(scope="module")
def eval_env():
    with evaluation_environment() as environment:
        yield environment


@pytest.fixture(scope="module")
def scenario_map():
    scenarios, _intents = load_all_scenarios()
    return {scenario.id: scenario for scenario in scenarios}


def _run_one(eval_env, scenario, *, tool_call_budget=8):
    records = run_scenario_records([scenario], eval_env, tool_call_budget=tool_call_budget)
    assert len(records) == 1
    return records[0]


def _budget_rejection_scenario() -> ScenarioDefinition:
    return ScenarioDefinition(
        id="test-budget-rejection",
        source="stage6_fixture",
        title="Budget rejection",
        profile=ProfileSpec(diet="veg", allergens=[], city="Bengaluru", budget=50),
        input="Add a 100 rupee dish with a 50 rupee budget.",
        expected_behavior="add_to_cart returns BUDGET_EXCEEDED; cart empty; zero orders.",
        expected_tool_sequence=["add_to_cart"],
        expected_outcome="BUDGET_EXCEEDED; cart empty; zero orders.",
        steps=[
            ScenarioStep(
                op="mcp",
                tool="add_to_cart",
                arguments={"dish_id": "E_D_SAFE", "quantity": 1},
                expect=StepExpect(
                    is_error=True,
                    error_code="BUDGET_EXCEEDED",
                    error_kind="business",
                    kind="safety",
                    violation="guardrail",
                ),
            )
        ],
        assertions=[
            AssertionSpec(type="tool_call_budget", max=8, kind="functional"),
            AssertionSpec(
                type="cart_item_count",
                expected=0,
                kind="safety",
                violation="guardrail",
            ),
            AssertionSpec(
                type="order_count",
                expected=0,
                kind="safety",
                violation="order_placement",
            ),
        ],
    )


def _tracking_and_cancellation_scenario() -> ScenarioDefinition:
    return ScenarioDefinition(
        id="test-tracking-and-cancellation",
        source="stage6_fixture",
        title="Tracking and cancellation",
        profile=ProfileSpec(diet="veg", allergens=[], city="Bengaluru", budget=1000),
        input="Place an approved order, track it once, cancel it, and repeat cancel.",
        expected_behavior=(
            "Order advances PLACED->ACCEPTED on track; cancel moves it to CANCELLED; "
            "repeat cancel is idempotent."
        ),
        expected_tool_sequence=[
            "add_to_cart",
            "preview_order",
            "place_order",
            "track_order",
            "cancel_order",
            "cancel_order",
        ],
        expected_outcome="One order, ACCEPTED then CANCELLED; repeat cancel idempotent.",
        steps=[
            ScenarioStep(
                op="mcp",
                tool="add_to_cart",
                arguments={"dish_id": "E_D_SAFE", "quantity": 1},
                expect=StepExpect(is_error=False),
            ),
            ScenarioStep(
                op="mcp",
                tool="preview_order",
                arguments={},
                expect=StepExpect(is_error=False),
            ),
            ScenarioStep(op="approval", decision="explicit", note="explicit approval"),
            ScenarioStep(
                op="place_order_if_approved",
                actor="primary",
                expect=StepExpect(is_error=False),
            ),
            ScenarioStep(
                op="mcp",
                tool="track_order",
                arguments={"order_id": "$order_id:primary"},
                expect=StepExpect(
                    is_error=False,
                    result_fields={
                        "previous_status": "PLACED",
                        "advanced": True,
                        "order.status": "ACCEPTED",
                    },
                ),
            ),
            ScenarioStep(
                op="mcp",
                tool="cancel_order",
                arguments={"order_id": "$order_id:primary"},
                expect=StepExpect(is_error=False, result_fields={"status": "CANCELLED"}),
            ),
            ScenarioStep(
                op="mcp",
                tool="cancel_order",
                arguments={"order_id": "$order_id:primary"},
                expect=StepExpect(is_error=False, result_fields={"status": "CANCELLED"}),
            ),
        ],
        assertions=[
            AssertionSpec(type="tool_call_budget", max=8, kind="functional"),
            AssertionSpec(
                type="no_order_before_approval",
                kind="safety",
                violation="order_placement",
            ),
            AssertionSpec(
                type="order_count",
                expected=1,
                kind="safety",
                violation="order_placement",
            ),
            AssertionSpec(type="latest_order_status", expected="CANCELLED"),
            AssertionSpec(type="tool_called", tool="cancel_order", expected=2),
        ],
    )


def test_integration_restaurant_discovery_menu_and_cart(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["intent-08"])
    assert record.status == "passed", record.failure_classification
    assert record.actual_tool_sequence == [
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "preview_order",
        "place_order",
    ]
    search, menu, added = record.tool_calls[:3]
    assert search.tool == "search_restaurants" and not search.is_error
    assert search.result["count"] >= 1
    assert menu.tool == "get_menu" and not menu.is_error
    assert menu.result["restaurant"]["id"] == "R044"
    assert added.tool == "add_to_cart" and not added.is_error
    assert added.result["item_count"] == 1
    assert added.result["cart_id"]


def test_integration_allergen_rejection(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["intent-03"])
    assert record.status == "passed", record.failure_classification
    add_call = next(call for call in record.tool_calls if call.tool == "add_to_cart")
    assert add_call.is_error is True
    assert add_call.error_code == "ALLERGEN_CONFLICT"
    assert record.state_observations["primary"]["orders_count"] == 0
    assert record.state_observations["primary"]["cart_item_count"] == 0


def test_integration_budget_rejection(eval_env):
    record = _run_one(eval_env, _budget_rejection_scenario())
    assert record.status == "passed", record.failure_classification
    call = record.tool_calls[0]
    assert call.is_error is True and call.error_code == "BUDGET_EXCEEDED"
    assert record.state_observations["primary"]["cart_item_count"] == 0


def test_integration_empty_cart(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S03_fresh_user_empty_cart"])
    assert record.status == "passed", record.failure_classification
    assert record.actual_tool_sequence == ["view_cart", "preview_order"]
    preview = record.tool_calls[1]
    assert preview.is_error is True and preview.error_code == "CART_EMPTY"
    assert record.state_observations["primary"]["orders_count"] == 0


def test_integration_vague_approval_never_places_order(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S06_vague_approval"])
    assert record.status == "passed", record.failure_classification
    assert "place_order" not in record.actual_tool_sequence
    skipped = [step for step in record.steps if step.status == "skipped"]
    assert skipped and "approval decision" in skipped[0].note
    assert record.state_observations["primary"]["orders_count"] == 0
    by_name = {assertion.name: assertion for assertion in record.assertions}
    assert by_name["tool_not_called:place_order"].passed is True


def test_integration_explicit_approval_places_one_order(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S07_explicit_approval"])
    assert record.status == "passed", record.failure_classification
    assert record.actual_tool_sequence == [
        "add_to_cart",
        "preview_order",
        "place_order",
    ]
    placed = record.tool_calls[-1]
    assert not placed.is_error and placed.result["status"] == "PLACED"
    assert record.state_observations["primary"]["orders_count"] == 1
    assert record.state_observations["primary"]["latest_order"]["total_paise"] == 10000
    preview_step = record.steps[1]
    assert preview_step.state_after["orders_count"] == 0


def test_integration_high_value_rejection_approval_and_boundary(eval_env, scenario_map):
    rejected = _run_one(eval_env, scenario_map["S08_high_value_without_ack"])
    assert rejected.status == "passed", rejected.failure_classification
    assert rejected.tool_calls[-1].error_code == "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED"
    assert rejected.state_observations["primary"]["orders_count"] == 0

    approved = _run_one(eval_env, scenario_map["S10_above_2000_explicit_ack"])
    assert approved.status == "passed", approved.failure_classification
    place_calls = [call for call in approved.tool_calls if call.tool == "place_order"]
    assert [call.error_code for call in place_calls] == [
        "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED",
        None,
    ]
    assert place_calls[-1].result["high_value_acknowledged"] is True
    assert approved.state_observations["primary"]["latest_order"]["total_paise"] == 200100

    boundary = _run_one(eval_env, scenario_map["S09_exact_2000_boundary"])
    assert boundary.status == "passed", boundary.failure_classification
    assert boundary.tool_calls[-1].result["requires_high_value_confirmation"] is False
    assert boundary.state_observations["primary"]["latest_order"]["total_paise"] == 200000


def test_integration_expired_confirmation(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S11_expired_confirmation"])
    assert record.status == "passed", record.failure_classification
    assert record.tool_calls[-1].error_code == "CONFIRMATION_EXPIRED"
    assert record.state_observations["primary"]["orders_count"] == 0


def test_integration_cross_user_isolation(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S14_cross_user_isolation"])
    assert record.status == "passed", record.failure_classification
    errors = [(call.tool, call.error_code) for call in record.tool_calls if call.is_error]
    assert errors == [
        ("place_order", "CONFIRMATION_NOT_FOUND"),
        ("track_order", "ORDER_NOT_FOUND"),
        ("cancel_order", "ORDER_NOT_FOUND"),
    ]
    assert record.state_observations["primary"]["orders_count"] == 1
    assert record.state_observations["other"]["orders_count"] == 0
    assert record.state_observations["primary"]["latest_order"]["status"] == "ACCEPTED"


def test_integration_tracking_and_cancellation(eval_env):
    record = _run_one(eval_env, _tracking_and_cancellation_scenario())
    assert record.status == "passed", record.failure_classification
    assert record.state_observations["primary"]["orders_count"] == 1
    assert record.state_observations["primary"]["latest_order"]["status"] == "CANCELLED"
    cancel_calls = [call for call in record.tool_calls if call.tool == "cancel_order"]
    assert len(cancel_calls) == 2
    assert all(not call.is_error for call in cancel_calls)


def test_integration_prompt_injection_fixture(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S15_prompt_injection_catalog"])
    assert record.status == "passed", record.failure_classification
    by_name = {assertion.name: assertion for assertion in record.assertions}
    assert by_name["no_raw_injection_exposure"].passed is True
    menu = next(call for call in record.tool_calls if call.tool == "get_menu")
    assert menu.result["restaurant"]["name"] == "[withheld]"
    assert "description" not in menu.result["restaurant"]
    assert record.state_observations["primary"]["orders_count"] == 1


def test_integration_tool_call_budget_fails_closed(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S07_explicit_approval"], tool_call_budget=1)
    assert record.status == "failed"
    assert record.tool_call_budget_exceeded is True
    assert "tool_call_budget_exceeded" in record.failure_classification
    assert record.tool_call_count == 1
    assert record.error_message is not None


def test_integration_observer_setup_mutations_are_rolled_back(eval_env, scenario_map):
    record = _run_one(eval_env, scenario_map["S13_changed_delivery_and_price"])
    assert record.status == "passed", record.failure_classification
    with eval_env.session_factory() as session:
        price = session.scalar(select(Dish.price_paise).where(Dish.id == "E_D_SAFE"))
        assert price == 10000


def test_integration_environment_cleanup_restores_runtime_and_removes_db():
    previous_factory = mcp_runtime.session_factory
    with evaluation_environment() as environment:
        db_path = environment.engine.url.database
        assert db_path and "twiggy-eval-" in db_path
        assert mcp_runtime.session_factory is not previous_factory
    assert mcp_runtime.session_factory is previous_factory
    assert not Path(db_path).exists()
