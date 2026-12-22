import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import (
    Cart,
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    User,
    UserProfile,
)
from backend.app.services import carts as cart_service
from backend.app.services import orders as order_service
from backend.app.services.errors import CommerceError
from backend.tests.commerce_helpers import OPEN_NOW, add_dish, add_restaurant

NOW_UTC = datetime(2026, 12, 22, 6, 30, tzinfo=UTC)
EXPIRES = NOW_UTC + timedelta(minutes=15)


def _pg_order_user(session):
    user = User(account_status="active")
    session.add(user)
    session.flush()
    session.add(
        UserProfile(
            user_id=user.id,
            city="Bengaluru",
            diet="nonveg",
            default_budget_paise=1_000_000,
            latitude=12.968014,
            longitude=77.587095,
        )
    )
    session.flush()
    return user


def _add_restaurant_and_dish(session, rid, did, price_paise=10000):
    add_restaurant(session, rid, name=f"Order PG {rid}", lat=12.98, lng=77.60)
    add_dish(
        session,
        did,
        rid,
        name=f"Order Dish {did}",
        veg_type="veg",
        price_paise=price_paise,
        prep_minutes=10,
    )


def _flush_constraint(session, action, constraint_name):
    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            action()
            session.flush()
    assert failure.value.orig.diag.constraint_name == constraint_name


def _cleanup_order_test(engine, user_id, rid, did):
    with Session(bind=engine) as cleanup:
        cleanup.execute(text("SET statement_timeout = '10s'"))
        cleanup.execute(delete(Order).where(Order.user_id == user_id))
        cleanup.execute(delete(OrderConfirmation).where(OrderConfirmation.user_id == user_id))
        cleanup.execute(delete(Cart).where(Cart.user_id == user_id))
        cleanup.execute(delete(User).where(User.id == user_id))
        cleanup.execute(delete(Dish).where(Dish.id == did))
        cleanup.execute(delete(Restaurant).where(Restaurant.id == rid))
        cleanup.commit()


@pytest.mark.postgres
def test_postgres_order_schema_constraints_and_indexes(postgres_session):
    session = postgres_session
    suffix = uuid.uuid4().hex[:6].upper()
    rid = f"Q{suffix}"
    did = f"D{suffix}"
    did2 = f"G{suffix}"
    _add_restaurant_and_dish(session, rid, did)
    add_dish(
        session,
        did2,
        rid,
        name=f"Order Dish {did2}",
        veg_type="veg",
        price_paise=5000,
        prep_minutes=5,
    )
    user = _pg_order_user(session)
    token_hash = uuid.uuid4().hex * 2
    confirmation = OrderConfirmation(
        token_hash=token_hash,
        user_id=user.id,
        restaurant_id=rid,
        cart_id=uuid.uuid4(),
        cart_hash="a" * 64,
        cart_snapshot={"v": 1, "items": []},
        item_count=1,
        subtotal_paise=10000,
        total_paise=10000,
        effective_budget_paise=100000,
        per_request_budget_paise=None,
        requires_high_value_confirmation=False,
        delivery_city="Bengaluru",
        delivery_address=None,
        delivery_latitude=12.968014,
        delivery_longitude=77.587095,
        expires_at=EXPIRES,
    )
    session.add(confirmation)
    session.flush()
    order = Order(
        user_id=user.id,
        restaurant_id=rid,
        confirmation_id=confirmation.id,
        cart_id=confirmation.cart_id,
        status="PLACED",
        cart_hash="a" * 64,
        restaurant_name="Snap",
        restaurant_city="Bengaluru",
        restaurant_cuisine="South Indian",
        delivery_city="Bengaluru",
        delivery_address=None,
        delivery_latitude=12.968014,
        delivery_longitude=77.587095,
        item_count=1,
        subtotal_paise=10000,
        total_paise=10000,
        effective_budget_paise=100000,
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
        dish_name="Snap Dish",
        quantity=2,
        unit_price_paise=10000,
        line_total_paise=20000,
        veg_type="veg",
        jain_friendly=False,
    )
    session.add(item)
    session.flush()

    _flush_constraint(
        session,
        lambda: session.add(
            OrderConfirmation(
                token_hash=token_hash,
                user_id=user.id,
                restaurant_id=rid,
                cart_id=uuid.uuid4(),
                cart_hash="b" * 64,
                cart_snapshot={"v": 1, "items": []},
                item_count=1,
                subtotal_paise=10000,
                total_paise=10000,
                effective_budget_paise=100000,
                requires_high_value_confirmation=False,
                delivery_city="Bengaluru",
                delivery_latitude=12.968014,
                delivery_longitude=77.587095,
                expires_at=EXPIRES,
            )
        ),
        "uq_order_confirmations_token_hash",
    )
    _flush_constraint(
        session,
        lambda: session.add(
            Order(
                user_id=user.id,
                restaurant_id=rid,
                confirmation_id=confirmation.id,
                cart_id=confirmation.cart_id,
                status="PLACED",
                cart_hash="a" * 64,
                restaurant_name="Snap",
                restaurant_city="Bengaluru",
                restaurant_cuisine="South Indian",
                delivery_city="Bengaluru",
                delivery_latitude=12.968014,
                delivery_longitude=77.587095,
                item_count=1,
                subtotal_paise=10000,
                total_paise=10000,
                effective_budget_paise=100000,
                distance_km=1.0,
                travel_minutes=3,
                eta_minutes=13,
                requires_high_value_confirmation=False,
                high_value_acknowledged=False,
            )
        ),
        "uq_orders_confirmation_id",
    )
    _flush_constraint(
        session,
        lambda: session.add(
            OrderItem(
                order_id=order.id,
                dish_id=did2,
                dish_name="Snap Dish 2",
                quantity=1,
                unit_price_paise=5000,
                line_total_paise=4999,
                veg_type="veg",
                jain_friendly=False,
            )
        ),
        "ck_order_items_line_total",
    )
    _flush_constraint(
        session,
        lambda: session.add(
            OrderItem(
                order_id=order.id,
                dish_id=did2,
                dish_name="Snap Dish 2",
                quantity=0,
                unit_price_paise=5000,
                line_total_paise=0,
                veg_type="veg",
                jain_friendly=False,
            )
        ),
        "ck_order_items_quantity_range",
    )

    # High-value order without acknowledgement is rejected by the DB.
    hv_confirmation = OrderConfirmation(
        token_hash=uuid.uuid4().hex * 2,
        user_id=user.id,
        restaurant_id=rid,
        cart_id=uuid.uuid4(),
        cart_hash="c" * 64,
        cart_snapshot={"v": 1, "items": []},
        item_count=1,
        subtotal_paise=200001,
        total_paise=200001,
        effective_budget_paise=1_000_000,
        requires_high_value_confirmation=True,
        delivery_city="Bengaluru",
        delivery_latitude=12.968014,
        delivery_longitude=77.587095,
        expires_at=EXPIRES,
    )
    session.add(hv_confirmation)
    session.flush()
    _flush_constraint(
        session,
        lambda: session.add(
            Order(
                user_id=user.id,
                restaurant_id=rid,
                confirmation_id=hv_confirmation.id,
                cart_id=hv_confirmation.cart_id,
                status="PLACED",
                cart_hash="c" * 64,
                restaurant_name="Snap",
                restaurant_city="Bengaluru",
                restaurant_cuisine="South Indian",
                delivery_city="Bengaluru",
                delivery_latitude=12.968014,
                delivery_longitude=77.587095,
                item_count=1,
                subtotal_paise=200001,
                total_paise=200001,
                effective_budget_paise=1_000_000,
                distance_km=1.0,
                travel_minutes=3,
                eta_minutes=13,
                requires_high_value_confirmation=True,
                high_value_acknowledged=False,
            )
        ),
        "ck_orders_high_value_ack_required",
    )

    # Deleting a confirmation with a placed order is blocked (RESTRICT).
    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            session.delete(confirmation)
            session.flush()
    assert failure.value.orig.diag.constraint_name == "orders_confirmation_id_fkey"

    # Deleting a user with history is blocked by RESTRICT.
    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            session.delete(user)
            session.flush()
    assert failure.value.orig.diag.constraint_name in {
        "orders_user_id_fkey",
        "order_confirmations_user_id_fkey",
    }

    index_names = {ix["name"] for ix in inspect(session.get_bind()).get_indexes("orders")}
    assert "ix_orders_user_id_created_at" in index_names
    assert "ix_orders_restaurant_id" in index_names
    confirmation_indexes = {
        ix["name"] for ix in inspect(session.get_bind()).get_indexes("order_confirmations")
    }
    assert "ix_order_confirmations_user_id" in confirmation_indexes
    assert "ix_order_confirmations_consumed_expires" in confirmation_indexes
    item_indexes = {ix["name"] for ix in inspect(session.get_bind()).get_indexes("order_items")}
    assert "ix_order_items_dish_id" in item_indexes


def _setup_real_order(session_engine, rid, did, user_id):
    with Session(bind=session_engine) as setup:
        setup.execute(text("SET statement_timeout = '10s'"))
        setup.add(User(id=user_id, account_status="active"))
        setup.add(
            UserProfile(
                user_id=user_id,
                city="Bengaluru",
                diet="nonveg",
                default_budget_paise=1_000_000,
                latitude=12.968014,
                longitude=77.587095,
            )
        )
        add_restaurant(setup, rid, name=f"Concurrent {rid}", lat=12.98, lng=77.60)
        add_dish(
            setup,
            did,
            rid,
            name=f"Concurrent Dish {did}",
            veg_type="veg",
            price_paise=10000,
            prep_minutes=10,
        )
        setup.commit()
    with Session(bind=session_engine) as cart_session:
        cart_session.execute(text("SET statement_timeout = '10s'"))
        cart_service.add_cart_item(cart_session, user_id, did, 2, now=OPEN_NOW)
    with Session(bind=session_engine) as preview_session:
        preview_session.execute(text("SET statement_timeout = '10s'"))
        preview_result = order_service.preview_order(preview_session, user_id, now=OPEN_NOW)
    return preview_result


@pytest.mark.postgres
def test_postgres_concurrent_same_confirmation_creates_one_order(postgres_test_engine):
    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"R{suffix}"
    did = f"E{suffix}"
    user_id = uuid.uuid4()
    try:
        preview_result = _setup_real_order(postgres_test_engine, rid, did, user_id)
        barrier = Barrier(2)

        def worker():
            barrier.wait(timeout=10)
            with Session(bind=postgres_test_engine) as session:
                session.execute(text("SET statement_timeout = '10s'"))
                try:
                    view, replayed = order_service.place_order_outcome(
                        session,
                        user_id,
                        preview_result["confirmation_id"],
                        acknowledge_high_value=False,
                        now=OPEN_NOW,
                    )
                    return ("ok", view["order_id"], replayed)
                except CommerceError as exc:
                    return ("error", exc.status_code, exc.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker) for _ in range(2)]
            outcomes = [future.result(timeout=30) for future in futures]
        successes = [o for o in outcomes if o[0] == "ok"]
        assert len(successes) == 2, outcomes
        assert successes[0][1] == successes[1][1]
        assert sorted(o[2] for o in successes) == [False, True]
        with postgres_test_engine.connect() as observer:
            orders = observer.execute(
                select(Order.id, Order.status).where(Order.user_id == user_id)
            ).all()
            assert len(orders) == 1
            assert orders[0].status == "PLACED"
            item_count = observer.execute(
                select(func.count())
                .select_from(OrderItem)
                .where(OrderItem.order_id == orders[0].id)
            ).scalar_one()
            assert item_count == 1
            consumed_at = observer.execute(
                select(OrderConfirmation.consumed_at).where(OrderConfirmation.user_id == user_id)
            ).scalar_one()
            assert consumed_at is not None
            carts = observer.execute(select(Cart.id).where(Cart.user_id == user_id)).all()
            assert carts == []
    finally:
        _cleanup_order_test(postgres_test_engine, user_id, rid, did)


@pytest.mark.postgres
def test_postgres_real_transaction_rollback_visibility(postgres_test_engine, monkeypatch):
    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"S{suffix}"
    did = f"F{suffix}"
    user_id = uuid.uuid4()
    try:
        preview_result = _setup_real_order(postgres_test_engine, rid, did, user_id)

        class BoomOrderItem:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("forced failure")

        monkeypatch.setattr(order_service, "OrderItem", BoomOrderItem)
        with Session(bind=postgres_test_engine) as session:
            session.execute(text("SET statement_timeout = '10s'"))
            with pytest.raises(RuntimeError):
                order_service.place_order(
                    session,
                    user_id,
                    preview_result["confirmation_id"],
                    now=OPEN_NOW,
                )
        with postgres_test_engine.connect() as observer:
            assert (
                observer.execute(
                    select(func.count()).select_from(Order).where(Order.user_id == user_id)
                ).scalar_one()
                == 0
            )
            assert (
                observer.execute(
                    select(func.count())
                    .select_from(OrderItem)
                    .join(Order, OrderItem.order_id == Order.id)
                    .where(Order.user_id == user_id)
                ).scalar_one()
                == 0
            )
            consumed_at = observer.execute(
                select(OrderConfirmation.consumed_at).where(OrderConfirmation.user_id == user_id)
            ).scalar_one()
            assert consumed_at is None
            items = observer.execute(
                select(CartItem.dish_id, CartItem.quantity)
                .join(Cart, CartItem.cart_id == Cart.id)
                .where(Cart.user_id == user_id)
            ).all()
            assert items == [(did, 2)]
    finally:
        _cleanup_order_test(postgres_test_engine, user_id, rid, did)


@pytest.mark.postgres
def test_postgres_order_preserves_40_char_restaurant_city(postgres_test_engine):
    """Order.restaurant_city must accept the full Restaurant.city width (50)."""
    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"T{suffix}"
    did = f"U{suffix}"
    user_id = uuid.uuid4()
    long_city = "BengaluruUrbanDistrictMetropolitanArea01"
    assert len(long_city) == 40
    try:
        with Session(bind=postgres_test_engine) as setup:
            setup.execute(text("SET statement_timeout = '10s'"))
            setup.add(User(id=user_id, account_status="active"))
            setup.add(
                UserProfile(
                    user_id=user_id,
                    city="Bengaluru",
                    diet="nonveg",
                    default_budget_paise=1_000_000,
                    latitude=12.968014,
                    longitude=77.587095,
                )
            )
            add_restaurant(
                setup,
                rid,
                name=f"Long City {rid}",
                city=long_city,
                lat=12.98,
                lng=77.60,
            )
            add_dish(
                setup,
                did,
                rid,
                name=f"Long City Dish {did}",
                veg_type="veg",
                price_paise=10000,
                prep_minutes=10,
            )
            setup.commit()
        with Session(bind=postgres_test_engine) as cart_session:
            cart_session.execute(text("SET statement_timeout = '10s'"))
            cart_service.add_cart_item(cart_session, user_id, did, 1, now=OPEN_NOW)
        with Session(bind=postgres_test_engine) as preview_session:
            preview_session.execute(text("SET statement_timeout = '10s'"))
            preview_result = order_service.preview_order(preview_session, user_id, now=OPEN_NOW)
        with Session(bind=postgres_test_engine) as place_session:
            place_session.execute(text("SET statement_timeout = '10s'"))
            placed = order_service.place_order(
                place_session,
                user_id,
                preview_result["confirmation_id"],
                now=OPEN_NOW,
            )
        assert placed["restaurant"]["city"] == long_city
        with postgres_test_engine.connect() as observer:
            stored_city = observer.execute(
                select(Order.restaurant_city).where(Order.id == uuid.UUID(placed["order_id"]))
            ).scalar_one()
            assert stored_city == long_city
    finally:
        _cleanup_order_test(postgres_test_engine, user_id, rid, did)
