import asyncio
import uuid
from types import SimpleNamespace

import pytest
from mcp import Client
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from backend.app.core.security import expiration, issue_token
from backend.app.models import (
    AuthToken,
    Cart,
    Dish,
    Order,
    OrderConfirmation,
    Restaurant,
    User,
    UserProfile,
)
from backend.app.services import carts as cart_service
from backend.app.services import orders as order_service
from backend.app.services import restaurants as restaurant_service
from backend.tests.commerce_helpers import OPEN_NOW, add_dish, add_restaurant
from backend.tests.mcp_helpers import BearerAuth, mcp_http_server


class _Result:
    def __init__(self, result):
        self.is_error = result.is_error
        self.structured_content = result.structured_content
        self.content = [getattr(item, "text", str(item)) for item in result.content]

    @property
    def payload(self):
        assert self.structured_content is not None, self.content
        return self.structured_content


async def _call(base_url, token, tool, arguments=None):
    async with Client(f"{base_url}/mcp", auth=BearerAuth(token), mode="auto") as client:
        return _Result(await client.call_tool(tool, arguments or {}))


def _cleanup(engine, user_ids, rid, did):
    with Session(bind=engine) as session:
        session.execute(text("SET statement_timeout = '10s'"))
        session.execute(delete(Order).where(Order.user_id.in_(user_ids)))
        session.execute(delete(OrderConfirmation).where(OrderConfirmation.user_id.in_(user_ids)))
        session.execute(delete(Cart).where(Cart.user_id.in_(user_ids)))
        session.execute(delete(User).where(User.id.in_(user_ids)))
        session.execute(delete(Dish).where(Dish.id == did))
        session.execute(delete(Restaurant).where(Restaurant.id == rid))
        session.commit()


@pytest.mark.postgres
def test_postgres_mcp_concurrent_users_and_place_idempotency(postgres_test_engine, monkeypatch):
    monkeypatch.setattr(restaurant_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(cart_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(order_service, "ist_now", lambda: OPEN_NOW)

    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"M{suffix}"
    did = f"N{suffix}"
    users = []
    try:
        with Session(bind=postgres_test_engine) as setup:
            setup.execute(text("SET statement_timeout = '10s'"))
            add_restaurant(setup, rid, name=f"MCP PG {rid}", lat=12.98, lng=77.60)
            add_dish(
                setup,
                did,
                rid,
                name=f"MCP Dish {did}",
                veg_type="veg",
                price_paise=10000,
                prep_minutes=10,
            )
            for _ in range(2):
                user = User(account_status="active")
                setup.add(user)
                setup.flush()
                setup.add(
                    UserProfile(
                        user_id=user.id,
                        city="Bengaluru",
                        diet="nonveg",
                        default_budget_paise=1_000_000,
                        latitude=12.968014,
                        longitude=77.587095,
                    )
                )
                raw, digest = issue_token()
                setup.add(
                    AuthToken(
                        user_id=user.id,
                        token_hash=digest,
                        expires_at=expiration(24),
                    )
                )
                users.append(SimpleNamespace(user_id=user.id, token=raw))
            setup.commit()

        factory = lambda: Session(bind=postgres_test_engine)  # noqa: E731
        with mcp_http_server(factory) as base_url:
            user_a, user_b = users

            async def concurrent_cart_and_place():
                add_tasks = [
                    _call(base_url, user_a.token, "add_to_cart", {"dish_id": did, "quantity": 1}),
                    _call(base_url, user_b.token, "add_to_cart", {"dish_id": did, "quantity": 2}),
                ]
                cart_a, cart_b = await asyncio.gather(*add_tasks)
                assert cart_a.is_error is False
                assert cart_b.is_error is False
                assert cart_a.payload["cart_id"] != cart_b.payload["cart_id"]
                assert cart_a.payload["total_paise"] == 10000
                assert cart_b.payload["total_paise"] == 20000

                preview = await _call(base_url, user_a.token, "preview_order", {})
                assert preview.is_error is False
                confirmation = preview.payload["confirmation_id"]
                placed = await asyncio.gather(
                    _call(
                        base_url,
                        user_a.token,
                        "place_order",
                        {"confirmation_id": confirmation},
                    ),
                    _call(
                        base_url,
                        user_a.token,
                        "place_order",
                        {"confirmation_id": confirmation},
                    ),
                )
                assert all(not item.is_error for item in placed)
                order_ids = {item.payload["order_id"] for item in placed}
                assert len(order_ids) == 1
                assert sorted(item.payload["idempotent_replay"] for item in placed) == [
                    False,
                    True,
                ]
                order_id = placed[0].payload["order_id"]
                foreign_track = await _call(
                    base_url, user_b.token, "track_order", {"order_id": order_id}
                )
                assert foreign_track.is_error is True
                assert foreign_track.payload["error"]["code"] == "ORDER_NOT_FOUND"
                return order_id

            order_id = asyncio.run(concurrent_cart_and_place())
            with postgres_test_engine.connect() as observer:
                order_count = observer.execute(
                    select(func.count()).select_from(Order).where(Order.user_id == user_a.user_id)
                ).scalar_one()
                assert order_count == 1
                stored_id = observer.execute(
                    select(Order.id).where(Order.user_id == user_a.user_id)
                ).scalar_one()
                assert str(stored_id) == order_id
    finally:
        _cleanup(postgres_test_engine, [u.user_id for u in users], rid, did)
