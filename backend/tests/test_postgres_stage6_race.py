"""PostgreSQL-specific race regression tests (added but not executed here).

These tests require the runner-created disposable PostgreSQL test database
(``TEST_DATABASE_URL`` and the verification token). They are marked with the
``postgres`` marker and must be run explicitly with the token configured.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import settings
from backend.app.models import GeniePendingOrder, Order, OrderConfirmation, OrderItem
from backend.app.services.genie_approvals import get_pending_order
from backend.app.services.genie_conversations import create_conversation
from backend.app.services.genie_turns import create_or_get_turn
from backend.tests.commerce_helpers import add_dish, add_restaurant, add_user
from backend.tests.test_genie_phase4 import create_pending


@pytest.fixture
def race_engine(postgres_test_engine):
    Session = sessionmaker(bind=postgres_test_engine, expire_on_commit=False)
    yield Session
    Session = None


def _persist_placed_order(session, user_id):
    """Persist a minimal valid Order (with confirmation and item) and return it."""
    rid = uuid4().hex[:8]
    did = uuid4().hex[:8]
    add_restaurant(session, rid)
    dish = add_dish(session, did, rid)
    confirmation = OrderConfirmation(
        token_hash=uuid4().hex * 2,
        user_id=user_id,
        restaurant_id=rid,
        cart_id=uuid4(),
        cart_hash="a" * 64,
        cart_snapshot={"v": 1, "items": []},
        item_count=1,
        subtotal_paise=10_000,
        total_paise=10_000,
        effective_budget_paise=1_000_000,
        per_request_budget_paise=None,
        requires_high_value_confirmation=False,
        delivery_city="Bengaluru",
        delivery_address=None,
        delivery_latitude=12.968014,
        delivery_longitude=77.587095,
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
    )
    session.add(confirmation)
    session.flush()
    order = Order(
        user_id=user_id,
        restaurant_id=rid,
        confirmation_id=confirmation.id,
        cart_id=confirmation.cart_id,
        status="PLACED",
        cart_hash="a" * 64,
        restaurant_name="Order",
        restaurant_city="Bengaluru",
        restaurant_cuisine="South Indian",
        delivery_city="Bengaluru",
        delivery_address=None,
        delivery_latitude=12.968014,
        delivery_longitude=77.587095,
        item_count=1,
        subtotal_paise=10_000,
        total_paise=10_000,
        effective_budget_paise=1_000_000,
        distance_km=1.0,
        travel_minutes=3,
        eta_minutes=13,
        requires_high_value_confirmation=False,
        high_value_acknowledged=False,
    )
    session.add(order)
    session.flush()
    item = OrderItem(
        order_id=order.id,
        dish_id=did,
        dish_name=dish.name,
        quantity=1,
        unit_price_paise=10_000,
        line_total_paise=10_000,
        veg_type="veg",
        jain_friendly=False,
    )
    session.add(item)
    session.commit()
    return order


@pytest.mark.postgres
def test_postgres_stale_recovery_does_not_overwrite_a_placed_row(race_engine, monkeypatch):
    monkeypatch.setattr(
        settings,
        "genie_token_encryption_key",
        base64.b64encode(b"r" * 32).decode("ascii"),
    )
    user = add_user(race_engine())
    conversation = create_conversation(race_engine(), user_id=user.user_id)
    turn, _ = create_or_get_turn(
        race_engine(),
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="postgres-race",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(
        race_engine(), user.user_id, conversation.id, turn.id, 10_000
    )
    order = _persist_placed_order(race_engine(), user.user_id)

    first = race_engine()
    row = first.get(GeniePendingOrder, pending_order_id)
    row.status = "PLACING"
    row.placement_started_at = datetime.now(UTC) - timedelta(minutes=11)
    first.commit()

    second = race_engine()
    second.execute(
        update(GeniePendingOrder)
        .where(GeniePendingOrder.id == pending_order_id)
        .values(status="PLACED", placed_order_id=order.id)
    )
    second.commit()

    result = get_pending_order(second, user_id=user.user_id, pending_order_id=pending_order_id)
    assert result.status == "PLACED"
    assert result.placed_order_id == order.id
