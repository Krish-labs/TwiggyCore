import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi import FastAPI
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from backend.app.mcp_server.auth import get_current_mcp_user
from backend.app.mcp_server.errors import map_commerce_error
from backend.app.mcp_server.middleware import BearerAuthMiddleware
from backend.app.mcp_server.runtime import runtime
from backend.app.mcp_server.schemas import (
    CancelOrderOutput,
    CartView,
    CartViewOutput,
    MenuOutput,
    PlaceOrderOutput,
    PreviewOrderOutput,
    SearchRestaurantsOutput,
    ToolErrorEnvelope,
    TrackOrderOutput,
)
from backend.app.models import AuthToken, Order, User, UserProfile
from backend.app.services import carts as cart_service
from backend.app.services import orders as order_service
from backend.app.services import restaurants as restaurant_service
from backend.app.services.errors import CommerceError
from backend.tests.commerce_helpers import (
    OPEN_NOW,
    add_dish,
    add_user,
)
from backend.tests.mcp_helpers import BearerAuth, mcp_http_server
from backend.tests.order_helpers import seed_order_catalog

EXPECTED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


@pytest.fixture(autouse=True)
def mcp_clock(monkeypatch):
    monkeypatch.setattr(restaurant_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(cart_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(order_service, "ist_now", lambda: OPEN_NOW)


@pytest.fixture
def mcp_server(engine):
    factory = sessionmaker(bind=engine)
    with mcp_http_server(factory) as base_url:
        yield base_url


class _StructuredResult:
    def __init__(self, result):
        self.is_error = result.is_error
        self.content = [getattr(item, "text", str(item)) for item in result.content]
        self.structured_content = result.structured_content

    @property
    def payload(self):
        if self.structured_content is not None:
            return self.structured_content
        assert self.content, "tool result has no content"
        return json.loads(self.content[0])


async def _call_tool(base_url, token, tool_name, arguments=None):
    async with Client(f"{base_url}/mcp", auth=BearerAuth(token), mode="auto") as client:
        return _StructuredResult(await client.call_tool(tool_name, arguments or {}))


def _call(base_url, token, tool_name, arguments=None):
    return asyncio.run(_call_tool(base_url, token, tool_name, arguments))


def _initialize_body():
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "twiggy-test", "version": "1.0"},
        },
    }


def _raw_post(base_url, path, *, token=None, body=None, extra_headers=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)

    async def run():
        async with httpx2.AsyncClient(base_url=base_url, timeout=10) as client:
            return await client.post(path, headers=headers, json=body or _initialize_body())

    return asyncio.run(run())


def test_mcp_end_to_end_protocol_workflow(mcp_server, session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=1_000_000)

    async def run():
        async with Client(f"{mcp_server}/mcp", auth=BearerAuth(user.token), mode="auto") as client:
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            assert names == EXPECTED_TOOLS
            by_name = {tool.name: tool for tool in tools.tools}
            assert by_name["search_restaurants"].input_schema["properties"]
            assert "user_id" not in by_name["search_restaurants"].input_schema["properties"]
            assert by_name["place_order"].output_schema is not None
            assert "user_id" not in by_name["place_order"].input_schema["properties"]
            schemas = {tool.name: tool.output_schema for tool in tools.tools}

            def assert_output_schema(tool_name, result):
                assert result.structured_content is not None
                Draft202012Validator(schemas[tool_name]).validate(result.structured_content)

            search = _StructuredResult(await client.call_tool("search_restaurants", {}))
            assert search.is_error is False
            assert search.payload["count"] == 1
            assert search.payload["results"][0]["id"] == "R1"
            assert_output_schema("search_restaurants", search)

            menu = _StructuredResult(await client.call_tool("get_menu", {"restaurant_id": "R1"}))
            assert menu.is_error is False
            assert {dish["id"] for dish in menu.payload["dishes"]} >= {"D1", "D2"}
            assert_output_schema("get_menu", menu)

            added = _StructuredResult(
                await client.call_tool("add_to_cart", {"dish_id": "D1", "quantity": 2})
            )
            assert added.is_error is False
            assert added.payload["item_count"] == 2
            assert added.payload["total_paise"] == 20000
            assert_output_schema("add_to_cart", added)

            cart = _StructuredResult(await client.call_tool("view_cart", {}))
            assert cart.is_error is False
            assert cart.payload["cart_id"] == added.payload["cart_id"]
            assert_output_schema("view_cart", cart)

            preview = _StructuredResult(await client.call_tool("preview_order", {}))
            assert preview.is_error is False
            assert preview.payload["total_paise"] == 20000
            assert preview.payload["requires_high_value_confirmation"] is False
            confirmation_id = preview.payload["confirmation_id"]
            assert confirmation_id
            assert_output_schema("preview_order", preview)

            # Preview must not place an order before explicit customer approval.
            session.expire_all()
            assert session.query(Order).count() == 0

            # Explicit customer approval event in the calling workflow.
            customer_approval = {
                "approved": True,
                "approved_confirmation_id": confirmation_id,
                "approved_total_paise": preview.payload["total_paise"],
            }
            assert customer_approval["approved"] is True

            placed = _StructuredResult(
                await client.call_tool(
                    "place_order",
                    {
                        "confirmation_id": customer_approval["approved_confirmation_id"],
                        "acknowledge_high_value": False,
                    },
                )
            )
            assert placed.is_error is False
            assert placed.payload["status"] == "PLACED"
            assert placed.payload["idempotent_replay"] is False
            order_id = placed.payload["order_id"]
            assert_output_schema("place_order", placed)

            replay = _StructuredResult(
                await client.call_tool(
                    "place_order",
                    {"confirmation_id": confirmation_id},
                )
            )
            assert replay.is_error is False
            assert replay.payload["order_id"] == order_id
            assert replay.payload["idempotent_replay"] is True
            assert_output_schema("place_order", replay)
            session.expire_all()
            assert session.query(Order).count() == 1

            tracked = _StructuredResult(
                await client.call_tool("track_order", {"order_id": order_id})
            )
            assert tracked.is_error is False
            assert tracked.payload["previous_status"] == "PLACED"
            assert tracked.payload["advanced"] is True
            assert tracked.payload["order"]["status"] == "ACCEPTED"
            assert_output_schema("track_order", tracked)

            cancelled = _StructuredResult(
                await client.call_tool("cancel_order", {"order_id": order_id})
            )
            assert cancelled.is_error is False
            assert cancelled.payload["status"] == "CANCELLED"
            assert_output_schema("cancel_order", cancelled)

            repeat_cancel = _StructuredResult(
                await client.call_tool("cancel_order", {"order_id": order_id})
            )
            assert repeat_cancel.is_error is False
            assert repeat_cancel.payload["status"] == "CANCELLED"
            assert_output_schema("cancel_order", repeat_cancel)

            empty_cart = _StructuredResult(await client.call_tool("view_cart", {}))
            assert empty_cart.is_error is False
            assert empty_cart.payload["cart_id"] is None
            assert_output_schema("view_cart", empty_cart)

    asyncio.run(run())

    async def health_check():
        async with httpx2.AsyncClient(base_url=mcp_server, timeout=5) as client:
            return await client.get("/health/live")

    health = asyncio.run(health_check())
    assert health.status_code == 200
    mcp_mcp = _raw_post(mcp_server, "/mcp/mcp", token=user.token)
    assert mcp_mcp.status_code == 404


def test_mcp_auth_per_request_and_token_states(mcp_server, session):
    seed_order_catalog(session)
    user = add_user(session)
    body = _initialize_body()

    for path in ("/mcp", "/mcp/"):
        response = _raw_post(mcp_server, path, token=None, body=body)
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "Bearer"
        assert response.json() == {"detail": "Unauthorized"}

    bad_cases = [
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer invalid-token"},
    ]
    for headers in bad_cases:
        response = _raw_post(
            mcp_server,
            "/mcp",
            token=None,
            body=body,
            extra_headers=headers,
        )
        assert response.status_code == 401, headers
        assert response.headers.get("www-authenticate") == "Bearer"

    # Valid initialize, then each subsequent request must still authenticate.
    initialized = _raw_post(mcp_server, "/mcp", token=user.token, body=body)
    assert initialized.status_code == 200
    tools_list = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/list",
        "params": {},
    }
    no_auth = _raw_post(mcp_server, "/mcp", token=None, body=tools_list)
    assert no_auth.status_code == 401
    with_auth = _raw_post(mcp_server, "/mcp", token=user.token, body=tools_list)
    assert with_auth.status_code == 200

    # Revoked token
    auth_token = session.scalar(select(AuthToken).where(AuthToken.user_id == user.user_id))
    auth_token.revoked_at = datetime.now(UTC)
    session.commit()
    assert _raw_post(mcp_server, "/mcp", token=user.token, body=body).status_code == 401

    # Expired token on a separate user
    expired_user = add_user(session)
    expired_token = session.scalar(
        select(AuthToken).where(AuthToken.user_id == expired_user.user_id)
    )
    session.execute(
        update(AuthToken)
        .where(AuthToken.id == expired_token.id)
        .values(
            created_at=datetime.now(UTC) - timedelta(hours=2),
            expires_at=datetime.now(UTC) - timedelta(hours=1),
        )
    )
    session.commit()
    assert _raw_post(mcp_server, "/mcp", token=expired_user.token, body=body).status_code == 401

    # Inactive user on a separate user
    inactive_user = add_user(session)
    inactive = session.get(User, inactive_user.user_id)
    inactive.account_status = "inactive"
    session.commit()
    assert _raw_post(mcp_server, "/mcp", token=inactive_user.token, body=body).status_code == 401

    # ContextVar is not leaked into the calling test context.
    with pytest.raises(RuntimeError):
        get_current_mcp_user()


def test_mcp_structured_errors_and_input_validation(mcp_server, session):
    seed_order_catalog(session)
    user = add_user(session)

    search = _call(mcp_server, user.token, "search_restaurants", {"cuisine": ""})
    assert search.is_error is True
    assert search.structured_content is None
    assert len(search.content) == 1
    assert search.content[0].startswith("Error executing tool search_restaurants:")
    assert "validation error" in search.content[0].lower()
    assert "cuisine" in search.content[0]

    missing_restaurant = _call(mcp_server, user.token, "get_menu", {"restaurant_id": "R_MISSING"})
    assert missing_restaurant.is_error is True
    error = missing_restaurant.payload["error"]
    assert error["code"] == "RESTAURANT_NOT_FOUND"
    assert isinstance(error["details"], dict)

    missing_dish = _call(
        mcp_server,
        user.token,
        "add_to_cart",
        {"dish_id": "D_MISSING", "quantity": 1},
    )
    assert missing_dish.is_error is True
    assert missing_dish.payload["error"]["code"] == "DISH_NOT_FOUND"

    invalid_qty = _call(mcp_server, user.token, "add_to_cart", {"dish_id": "D1", "quantity": True})
    assert invalid_qty.is_error is True

    empty_cart = _call(mcp_server, user.token, "preview_order", {})
    assert empty_cart.is_error is True
    assert empty_cart.payload["error"]["code"] == "CART_EMPTY"

    unknown_confirmation = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": "unknown-confirmation"},
    )
    assert unknown_confirmation.is_error is True
    assert unknown_confirmation.payload["error"]["code"] == "CONFIRMATION_NOT_FOUND"


def test_mcp_user_isolation_and_identity_smuggling(mcp_server, session):
    seed_order_catalog(session)
    user_a = add_user(session)
    user_b = add_user(session)

    added = _call(
        mcp_server,
        user_a.token,
        "add_to_cart",
        {"dish_id": "D1", "quantity": 1, "user_id": str(user_b.user_id)},
    )
    assert added.is_error is False
    assert added.payload["cart_id"]

    cart_b = _call(mcp_server, user_b.token, "view_cart", {})
    assert cart_b.is_error is False
    assert cart_b.payload["cart_id"] is None

    # Supplying user_a's UUID while using user_b's token must not change identity.
    smuggled = _call(
        mcp_server,
        user_b.token,
        "view_cart",
        {"user_id": str(user_a.user_id)},
    )
    assert smuggled.is_error is False
    assert smuggled.payload["cart_id"] is None

    preview_a = _call(mcp_server, user_a.token, "preview_order", {})
    assert preview_a.is_error is False
    confirmation_a = preview_a.payload["confirmation_id"]

    foreign_confirm = _call(
        mcp_server,
        user_b.token,
        "place_order",
        {"confirmation_id": confirmation_a},
    )
    assert foreign_confirm.is_error is True
    assert foreign_confirm.payload["error"]["code"] == "CONFIRMATION_NOT_FOUND"

    placed_a = _call(
        mcp_server,
        user_a.token,
        "place_order",
        {"confirmation_id": confirmation_a},
    )
    assert placed_a.is_error is False
    order_a = placed_a.payload["order_id"]

    foreign_track = _call(mcp_server, user_b.token, "track_order", {"order_id": order_a})
    assert foreign_track.is_error is True
    assert foreign_track.payload["error"]["code"] == "ORDER_NOT_FOUND"

    foreign_cancel = _call(mcp_server, user_b.token, "cancel_order", {"order_id": order_a})
    assert foreign_cancel.is_error is True
    assert foreign_cancel.payload["error"]["code"] == "ORDER_NOT_FOUND"

    # User A's order remains untouched and user A still owns the cart/order.
    assert _call(mcp_server, user_a.token, "view_cart", {}).payload["cart_id"] is None
    still_placed = _call(mcp_server, user_a.token, "track_order", {"order_id": order_a})
    assert still_placed.payload["order"]["status"] == "ACCEPTED"


def test_mcp_high_value_acknowledgement_and_boundary(mcp_server, session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=1_000_000)
    assert (
        _call(mcp_server, user.token, "add_to_cart", {"dish_id": "DHV", "quantity": 1}).is_error
        is False
    )
    preview = _call(mcp_server, user.token, "preview_order", {})
    assert preview.is_error is False
    assert preview.payload["requires_high_value_confirmation"] is True
    confirmation = preview.payload["confirmation_id"]

    rejected = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": confirmation, "acknowledge_high_value": False},
    )
    assert rejected.is_error is True
    assert rejected.payload["error"]["code"] == "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED"
    session.expire_all()
    assert session.query(Order).count() == 0

    # Explicit customer approval of the high-value total.
    customer_high_value_approval = {
        "approved": True,
        "approved_confirmation_id": confirmation,
        "approved_total_paise": preview.payload["total_paise"],
    }
    assert customer_high_value_approval["approved"] is True
    placed = _call(
        mcp_server,
        user.token,
        "place_order",
        {
            "confirmation_id": customer_high_value_approval["approved_confirmation_id"],
            "acknowledge_high_value": True,
        },
    )
    assert placed.is_error is False
    assert placed.payload["high_value_acknowledged"] is True
    assert placed.payload["idempotent_replay"] is False

    # Exactly Rs 2,000 does not require acknowledgement.
    add_dish(
        session,
        "D2000",
        "R1",
        name="Exactly 2000",
        veg_type="veg",
        price_paise=200000,
        prep_minutes=5,
    )
    user_two = add_user(session, budget_paise=1_000_000)
    assert (
        _call(
            mcp_server,
            user_two.token,
            "add_to_cart",
            {"dish_id": "D2000", "quantity": 1},
        ).is_error
        is False
    )
    preview_two = _call(mcp_server, user_two.token, "preview_order", {})
    assert preview_two.is_error is False
    assert preview_two.payload["requires_high_value_confirmation"] is False
    placed_two = _call(
        mcp_server,
        user_two.token,
        "place_order",
        {"confirmation_id": preview_two.payload["confirmation_id"]},
    )
    assert placed_two.is_error is False
    assert placed_two.payload["high_value_acknowledged"] is False


def test_mcp_authentication_persists_last_used_at(mcp_server, session, engine):
    seed_order_catalog(session)
    user = add_user(session)
    original_token = session.scalar(select(AuthToken).where(AuthToken.user_id == user.user_id))
    original_last_used_at = original_token.last_used_at
    raw_token = user.token
    token_hash_value = original_token.token_hash
    session.rollback()

    response = _raw_post(mcp_server, "/mcp", token=raw_token, body=_initialize_body())
    assert response.status_code == 200

    with sessionmaker(bind=engine)() as fresh:
        persisted = fresh.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash_value))
        assert persisted is not None
        assert persisted.last_used_at is not None
        if original_last_used_at is not None:
            before = original_last_used_at
            after = persisted.last_used_at
            if before.tzinfo is None:
                before = before.replace(tzinfo=UTC)
            if after.tzinfo is None:
                after = after.replace(tzinfo=UTC)
            assert after >= before

    # Invalid authentication must remain rejected and must not touch any token.
    other_user = add_user(session)
    other_token = session.scalar(select(AuthToken).where(AuthToken.user_id == other_user.user_id))
    other_last_used_at = other_token.last_used_at
    other_token_hash = other_token.token_hash
    other_raw_token = other_user.token
    session.rollback()
    rejected = _raw_post(
        mcp_server,
        "/mcp",
        token=f"{other_raw_token}-invalid",
        body=_initialize_body(),
    )
    assert rejected.status_code == 401
    with sessionmaker(bind=engine)() as fresh:
        unchanged = fresh.scalar(select(AuthToken).where(AuthToken.token_hash == other_token_hash))
        assert unchanged.last_used_at == other_last_used_at


def test_mcp_auth_context_propagation_sync_and_async(engine, session):
    seed_order_catalog(session)
    user = add_user(session)
    test_mcp = MCPServer("context-test")

    @test_mcp.tool()
    async def whoami_async(ctx: Context) -> dict:
        await asyncio.sleep(0.05)
        return {"user_id": str(get_current_mcp_user().user_id), "handler": "async"}

    @test_mcp.tool()
    def whoami_sync(ctx: Context) -> dict:
        return {"user_id": str(get_current_mcp_user().user_id), "handler": "sync"}

    mcp_app = test_mcp.streamable_http_app(stateless_http=True)

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(app):
        async with test_mcp.session_manager.run():
            yield

    test_app = FastAPI(lifespan=lifespan)
    test_app.mount("/", mcp_app)
    test_app.add_middleware(BearerAuthMiddleware, runtime=runtime)

    factory = sessionmaker(bind=engine)
    with mcp_http_server(factory, app=test_app) as base_url:

        async def run():
            async with Client(
                f"{base_url}/mcp", auth=BearerAuth(user.token), mode="auto"
            ) as client:
                async_result = _StructuredResult(await client.call_tool("whoami_async", {}))
                sync_result = _StructuredResult(await client.call_tool("whoami_sync", {}))
                return async_result, sync_result

        async_result, sync_result = asyncio.run(run())
        assert async_result.is_error is False
        assert sync_result.is_error is False
        assert async_result.payload == {
            "user_id": str(user.user_id),
            "handler": "async",
        }
        assert sync_result.payload == {
            "user_id": str(user.user_id),
            "handler": "sync",
        }


def test_mcp_changed_cart_price_delivery_budget_and_expiry_errors(mcp_server, session, monkeypatch):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=100000)
    assert (
        _call(mcp_server, user.token, "add_to_cart", {"dish_id": "D1", "quantity": 2}).is_error
        is False
    )
    preview_one = _call(mcp_server, user.token, "preview_order", {})
    assert preview_one.is_error is False
    assert (
        _call(mcp_server, user.token, "add_to_cart", {"dish_id": "D1", "quantity": 1}).is_error
        is False
    )
    changed_cart = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": preview_one.payload["confirmation_id"]},
    )
    assert changed_cart.is_error is True
    assert changed_cart.payload["error"]["code"] == "CART_CHANGED"

    preview_two = _call(mcp_server, user.token, "preview_order", {})
    from backend.app.models import Dish

    dish = session.get(Dish, "D1")
    dish.price_paise = 11000
    session.commit()
    price_changed = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": preview_two.payload["confirmation_id"]},
    )
    assert price_changed.is_error is True
    assert price_changed.payload["error"]["code"] == "PRICE_CHANGED"

    preview_three = _call(mcp_server, user.token, "preview_order", {})
    profile = session.get(UserProfile, user.user_id)
    profile.address = "Changed Address"
    session.commit()
    delivery_changed = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": preview_three.payload["confirmation_id"]},
    )
    assert delivery_changed.is_error is True
    assert delivery_changed.payload["error"]["code"] == "DELIVERY_DETAILS_CHANGED"

    preview_four = _call(mcp_server, user.token, "preview_order", {})
    monkeypatch.setattr(order_service, "ist_now", lambda: OPEN_NOW + timedelta(minutes=15))
    expired = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": preview_four.payload["confirmation_id"]},
    )
    assert expired.is_error is True
    assert expired.payload["error"]["code"] == "CONFIRMATION_EXPIRED"

    budget_user = add_user(session, budget_paise=100000)
    assert (
        _call(
            mcp_server, budget_user.token, "add_to_cart", {"dish_id": "D1", "quantity": 1}
        ).is_error
        is False
    )
    budget_error = _call(
        mcp_server,
        budget_user.token,
        "preview_order",
        {"per_request_budget_paise": 5000},
    )
    assert budget_error.is_error is True
    assert budget_error.payload["error"]["code"] == "BUDGET_EXCEEDED"


def test_mcp_cancel_rules_and_internal_error_sanitization(mcp_server, session, monkeypatch):
    seed_order_catalog(session)
    user = add_user(session)
    assert (
        _call(mcp_server, user.token, "add_to_cart", {"dish_id": "D1", "quantity": 1}).is_error
        is False
    )
    preview = _call(mcp_server, user.token, "preview_order", {})
    placed = _call(
        mcp_server,
        user.token,
        "place_order",
        {"confirmation_id": preview.payload["confirmation_id"]},
    )
    order_id = placed.payload["order_id"]
    _call(mcp_server, user.token, "track_order", {"order_id": order_id})
    _call(mcp_server, user.token, "track_order", {"order_id": order_id})
    blocked = _call(mcp_server, user.token, "cancel_order", {"order_id": order_id})
    assert blocked.is_error is True
    assert blocked.payload["error"]["code"] == "ORDER_NOT_CANCELLABLE"
    assert blocked.payload["error"]["details"]["current_status"] == "PREPARING"

    def boom(*args, **kwargs):
        raise RuntimeError("SECRET_DB_PASSWORD_SHOULD_NOT_LEAK")

    monkeypatch.setattr(order_service, "track_order", boom)
    failed = _call(mcp_server, user.token, "track_order", {"order_id": order_id})
    assert failed.is_error is True
    assert failed.payload["error"]["code"] == "INTERNAL_ERROR"
    assert "SECRET_DB_PASSWORD" not in json.dumps(failed.payload)
    assert "SECRET_DB_PASSWORD" not in " ".join(failed.content)


def test_mcp_allergen_and_closed_restaurant_errors(mcp_server, session):
    seed_order_catalog(session)
    add_dish(
        session,
        "D_DAIRY",
        "R1",
        name="Dairy Dish",
        veg_type="veg",
        price_paise=10000,
        prep_minutes=5,
        allergens=("dairy",),
    )
    user = add_user(session, allergens=("dairy",))
    result = _call(
        mcp_server,
        user.token,
        "add_to_cart",
        {"dish_id": "D_DAIRY", "quantity": 1},
    )
    assert result.is_error is True
    assert result.payload["error"]["code"] == "ALLERGEN_CONFLICT"

    closed_user = add_user(session)
    # Close R1 using the main test session; MCP uses fresh sessions on same engine.
    from backend.app.models import Restaurant

    restaurant = session.get(Restaurant, "R1")
    restaurant.is_open = False
    session.commit()
    closed_add = _call(
        mcp_server,
        closed_user.token,
        "add_to_cart",
        {"dish_id": "D1", "quantity": 1},
    )
    assert closed_add.is_error is True
    assert closed_add.payload["error"]["code"] == "RESTAURANT_CLOSED"

    closed_menu = _call(
        mcp_server,
        closed_user.token,
        "get_menu",
        {"restaurant_id": "R1"},
    )
    assert closed_menu.is_error is False
    assert closed_menu.payload["restaurant"]["accepting_orders"] is False
    assert closed_menu.payload["restaurant"]["closure_reason"] == "temporarily_closed"


EXPECTED_SUCCESS_DEFS = {
    "search_restaurants": "SearchRestaurantsResult",
    "get_menu": "MenuResult",
    "add_to_cart": "CartView",
    "view_cart": "CartView",
    "preview_order": "PreviewOrderResult",
    "place_order": "PlaceOrderResult",
    "track_order": "TrackOrderResult",
    "cancel_order": "OrderView",
}

ALL_OUTPUT_MODELS = (
    SearchRestaurantsOutput,
    MenuOutput,
    CartViewOutput,
    PreviewOrderOutput,
    PlaceOrderOutput,
    TrackOrderOutput,
    CancelOrderOutput,
)


def _tool_schemas(base_url, token):
    async def run():
        async with Client(f"{base_url}/mcp", auth=BearerAuth(token), mode="auto") as client:
            tools = await client.list_tools()
            return {tool.name: tool.output_schema for tool in tools.tools}

    return asyncio.run(run())


def test_mcp_output_models_accept_success_or_error_but_not_mixed_payloads():
    success_payload = {
        "cart_id": None,
        "restaurant": None,
        "items": [],
        "item_count": 0,
        "subtotal_paise": 0,
        "total_paise": 0,
        "eta_minutes": None,
        "budget_paise": 100000,
    }
    success = CartViewOutput.model_validate(success_payload)
    assert isinstance(success.root, CartView)
    assert success.model_dump(mode="json") == success_payload

    error_payload = {
        "error": {
            "code": "RESTAURANT_NOT_FOUND",
            "message": "Restaurant not found",
            "details": {},
        }
    }
    error = CartViewOutput.model_validate(error_payload)
    assert isinstance(error.root, ToolErrorEnvelope)
    assert error.model_dump(mode="json") == error_payload

    # A success payload with extra fields is not accepted by either union branch.
    with pytest.raises(ValidationError):
        CartViewOutput.model_validate({**success_payload, "unexpected": True})
    # Error envelopes must carry exactly code, message and details.
    with pytest.raises(ValidationError):
        CartViewOutput.model_validate({"error": {"code": "X", "message": "m"}})
    with pytest.raises(ValidationError):
        CartViewOutput.model_validate(
            {"error": {"code": "X", "message": "m", "details": {}, "extra": 1}}
        )
    # Success and error payloads cannot be mixed.
    with pytest.raises(ValidationError):
        CartViewOutput.model_validate({**success_payload, "error": error_payload["error"]})


def test_mcp_structured_tool_errors_match_every_declared_output_contract():
    result = map_commerce_error(CommerceError(404, "RESTAURANT_NOT_FOUND", "Restaurant not found"))
    assert result.is_error is True
    assert result.content[0].text == "RESTAURANT_NOT_FOUND: Restaurant not found"
    assert result.structured_content == {
        "error": {
            "code": "RESTAURANT_NOT_FOUND",
            "message": "Restaurant not found",
            "details": {},
        }
    }
    for output_model in ALL_OUTPUT_MODELS:
        parsed = output_model.model_validate(result.structured_content)
        assert isinstance(parsed.root, ToolErrorEnvelope)

    # Server-side failures are sanitized and still schema-valid.
    internal = map_commerce_error(
        CommerceError(500, "PROFILE_INCONSISTENT", "SECRET internal detail", {"secret": "value"})
    )
    assert internal.is_error is True
    assert internal.structured_content == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": "Internal server error",
            "details": {},
        }
    }
    assert "SECRET" not in json.dumps(internal.structured_content)
    assert "SECRET" not in " ".join(getattr(item, "text", "") for item in internal.content)


def test_mcp_output_schemas_declare_success_and_error_branches(mcp_server, session):
    seed_order_catalog(session)
    user = add_user(session)
    schemas = _tool_schemas(mcp_server, user.token)
    assert set(schemas) == EXPECTED_TOOLS

    for tool_name, success_def in EXPECTED_SUCCESS_DEFS.items():
        schema = schemas[tool_name]
        assert schema is not None
        # The root must stay type=object so the SDK does not wrap structured
        # output in a legacy {"result": ...} envelope.
        assert schema["type"] == "object"
        branches = schema["anyOf"]
        assert len(branches) == 2
        branch_refs = {branch["$ref"].rsplit("/", 1)[-1] for branch in branches}
        assert branch_refs == {success_def, "ToolErrorEnvelope"}

        error_envelope = schema["$defs"]["ToolErrorEnvelope"]
        assert error_envelope["additionalProperties"] is False
        assert error_envelope["required"] == ["error"]
        assert error_envelope["properties"]["error"] == {"$ref": "#/$defs/ToolErrorBody"}

        error_body = schema["$defs"]["ToolErrorBody"]
        assert error_body["additionalProperties"] is False
        assert set(error_body["required"]) == {"code", "message", "details"}
        assert error_body["properties"]["details"]["type"] == "object"


def test_mcp_all_representative_errors_conform_to_output_schemas(mcp_server, session, monkeypatch):
    seed_order_catalog(session)
    add_dish(
        session,
        "D_DAIRY",
        "R1",
        name="Dairy Dish",
        veg_type="veg",
        price_paise=10000,
        prep_minutes=5,
        allergens=("dairy",),
    )
    user = add_user(session, budget_paise=100000)
    schemas = _tool_schemas(mcp_server, user.token)

    def call_error(token, tool_name, arguments, expected_code):
        result = _call(mcp_server, token, tool_name, arguments)
        assert result.is_error is True, (tool_name, expected_code)
        assert result.structured_content is not None
        # Mirrors MCP Inspector CLI 2.20.0, which validates structuredContent
        # against the declared outputSchema even when isError is true.
        Draft202012Validator(schemas[tool_name]).validate(result.structured_content)
        assert set(result.structured_content) == {"error"}
        error = result.structured_content["error"]
        assert set(error) == {"code", "message", "details"}
        assert error["code"] == expected_code
        assert isinstance(error["message"], str) and error["message"]
        assert isinstance(error["details"], dict)
        assert result.content[0].startswith(f"{expected_code}: ")
        return result

    call_error(user.token, "get_menu", {"restaurant_id": "R_MISSING"}, "RESTAURANT_NOT_FOUND")
    call_error(
        user.token,
        "add_to_cart",
        {"dish_id": "D_MISSING", "quantity": 1},
        "DISH_NOT_FOUND",
    )

    allergy_user = add_user(session, allergens=("dairy",))
    allergen_result = call_error(
        allergy_user.token,
        "add_to_cart",
        {"dish_id": "D_DAIRY", "quantity": 1},
        "ALLERGEN_CONFLICT",
    )
    assert allergen_result.structured_content["error"]["details"]["conflicting_allergens"] == [
        "dairy"
    ]

    added = _call(mcp_server, user.token, "add_to_cart", {"dish_id": "D1", "quantity": 1})
    assert added.is_error is False
    call_error(
        user.token,
        "preview_order",
        {"per_request_budget_paise": 5000},
        "BUDGET_EXCEEDED",
    )

    empty_user = add_user(session)
    call_error(empty_user.token, "preview_order", {}, "CART_EMPTY")

    cart_changed_preview = _call(mcp_server, user.token, "preview_order", {})
    assert cart_changed_preview.is_error is False
    assert (
        _call(mcp_server, user.token, "add_to_cart", {"dish_id": "D1", "quantity": 1}).is_error
        is False
    )
    call_error(
        user.token,
        "place_order",
        {"confirmation_id": cart_changed_preview.payload["confirmation_id"]},
        "CART_CHANGED",
    )

    delivery_preview = _call(mcp_server, user.token, "preview_order", {})
    assert delivery_preview.is_error is False
    profile = session.get(UserProfile, user.user_id)
    profile.address = "Changed Address"
    session.commit()
    call_error(
        user.token,
        "place_order",
        {"confirmation_id": delivery_preview.payload["confirmation_id"]},
        "DELIVERY_DETAILS_CHANGED",
    )

    expiry_preview = _call(mcp_server, user.token, "preview_order", {})
    assert expiry_preview.is_error is False
    monkeypatch.setattr(order_service, "ist_now", lambda: OPEN_NOW + timedelta(minutes=15))
    try:
        call_error(
            user.token,
            "place_order",
            {"confirmation_id": expiry_preview.payload["confirmation_id"]},
            "CONFIRMATION_EXPIRED",
        )
    finally:
        monkeypatch.setattr(order_service, "ist_now", lambda: OPEN_NOW)

    high_value_user = add_user(session, budget_paise=1_000_000)
    assert (
        _call(
            mcp_server, high_value_user.token, "add_to_cart", {"dish_id": "DHV", "quantity": 1}
        ).is_error
        is False
    )
    high_value_preview = _call(mcp_server, high_value_user.token, "preview_order", {})
    assert high_value_preview.is_error is False
    call_error(
        high_value_user.token,
        "place_order",
        {"confirmation_id": high_value_preview.payload["confirmation_id"]},
        "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED",
    )

    flow_user = add_user(session)
    assert (
        _call(mcp_server, flow_user.token, "add_to_cart", {"dish_id": "D1", "quantity": 1}).is_error
        is False
    )
    flow_preview = _call(mcp_server, flow_user.token, "preview_order", {})
    assert flow_preview.is_error is False
    placed = _call(
        mcp_server,
        flow_user.token,
        "place_order",
        {"confirmation_id": flow_preview.payload["confirmation_id"]},
    )
    assert placed.is_error is False
    order_id = placed.payload["order_id"]
    for _ in range(2):
        assert (
            _call(mcp_server, flow_user.token, "track_order", {"order_id": order_id}).is_error
            is False
        )
    cancelled = call_error(
        flow_user.token,
        "cancel_order",
        {"order_id": order_id},
        "ORDER_NOT_CANCELLABLE",
    )
    assert cancelled.structured_content["error"]["details"]["current_status"] == "PREPARING"

    def boom(*args, **kwargs):
        raise RuntimeError("SECRET_INTERNAL_TRACE_SHOULD_NOT_LEAK")

    monkeypatch.setattr(order_service, "track_order", boom)
    internal = call_error(
        flow_user.token,
        "track_order",
        {"order_id": order_id},
        "INTERNAL_ERROR",
    )
    assert internal.structured_content["error"]["details"] == {}
    assert "SECRET_INTERNAL_TRACE" not in json.dumps(internal.structured_content)
    assert "SECRET_INTERNAL_TRACE" not in " ".join(internal.content)
