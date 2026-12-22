import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import (
    Cart,
    CartItem,
    Dish,
    Restaurant,
    User,
    UserProfile,
)
from backend.app.services import carts as cart_service
from backend.app.services import restaurants as restaurant_service
from backend.app.services.errors import CommerceError
from backend.tests.commerce_helpers import (
    OPEN_NOW,
    add_dish,
    add_restaurant,
    add_user,
    auth_headers,
)


def _pg_user(session):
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


def _assert_constraint(session, record, constraint_name):
    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            session.add(record)
            session.flush()
    assert failure.value.orig.diag.constraint_name == constraint_name


def _cleanup_concurrent(engine, user_id, restaurant_ids, dish_ids):
    with Session(bind=engine) as cleanup:
        cleanup.execute(text("SET statement_timeout = '10s'"))
        cleanup.execute(delete(User).where(User.id == user_id))
        cleanup.execute(delete(Dish).where(Dish.id.in_(dish_ids)))
        cleanup.execute(delete(Restaurant).where(Restaurant.id.in_(restaurant_ids)))
        cleanup.commit()


def _wait_for_lock_wait(engine, application_name, timeout=10.0):
    """Wait until the identified worker is blocked on a PostgreSQL lock.

    Each poll uses a fresh connection: statistics reads inside the lock-holder's
    open transaction are cached and would not reflect the worker becoming blocked.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as observer:
            waiting = observer.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE application_name = :app AND wait_event_type = 'Lock'"
                ),
                {"app": application_name},
            ).scalar_one()
        if waiting:
            return
        time.sleep(0.02)
    raise AssertionError(f"{application_name} did not block on a lock")


def _add_concurrent_restaurant(session, rid, did, *, price_paise=10000):
    session.add(
        Restaurant(
            id=rid,
            name=f"Concurrent {rid}",
            city="Bengaluru",
            cuisine="South Indian",
            description="test description",
            lat=12.98,
            lng=77.60,
            rating=4.0,
            open_hours="10:00-23:00",
            is_open=True,
            price_band=2,
            suspicious=False,
            source_available=True,
        )
    )
    session.flush()
    session.add(
        Dish(
            id=did,
            restaurant_id=rid,
            name=f"Concurrent Dish {did}",
            veg_type="veg",
            jain_friendly=False,
            spice_level=1,
            price_paise=price_paise,
            prep_minutes=10,
            rating=4.0,
            is_quarantined=False,
            source_available=True,
        )
    )
    session.flush()


@pytest.mark.postgres
def test_postgres_cart_schema_constraints_and_indexes(postgres_session):
    session = postgres_session
    restaurant = add_restaurant(session, "PR001", name="PG Restaurant")
    dish_a = add_dish(session, "PD001", "PR001", name="PG Dish A")
    dish_b = add_dish(session, "PD002", "PR001", name="PG Dish B")
    user = _pg_user(session)
    cart = Cart(user_id=user.id, restaurant_id=restaurant.id)
    session.add(cart)
    session.flush()
    assert isinstance(cart.id, uuid.UUID)
    assert cart.id != user.id
    cart_id = cart.id
    session.add(CartItem(cart_id=cart.id, dish_id=dish_a.id, quantity=1))
    session.flush()

    _assert_constraint(
        session,
        Cart(user_id=user.id, restaurant_id=restaurant.id),
        "uq_carts_user_id",
    )
    _assert_constraint(
        session,
        Cart(user_id=uuid.uuid4(), restaurant_id=restaurant.id),
        "carts_user_id_fkey",
    )
    other_user = _pg_user(session)
    _assert_constraint(
        session,
        Cart(user_id=other_user.id, restaurant_id="NOPE"),
        "carts_restaurant_id_fkey",
    )

    other_cart = Cart(user_id=other_user.id, restaurant_id=restaurant.id)
    session.add(other_cart)
    session.flush()
    _assert_constraint(
        session,
        CartItem(cart_id=other_cart.id, dish_id=dish_a.id, quantity=0),
        "ck_cart_items_quantity_range",
    )
    _assert_constraint(
        session,
        CartItem(cart_id=other_cart.id, dish_id=dish_a.id, quantity=100),
        "ck_cart_items_quantity_range",
    )
    session.add(CartItem(cart_id=other_cart.id, dish_id=dish_b.id, quantity=2))
    session.flush()
    _assert_constraint(
        session,
        CartItem(cart_id=other_cart.id, dish_id=dish_b.id, quantity=3),
        "cart_items_pkey",
    )
    _assert_constraint(
        session,
        CartItem(cart_id=uuid.uuid4(), dish_id=dish_a.id, quantity=1),
        "cart_items_cart_id_fkey",
    )
    third_user = _pg_user(session)
    third_cart = Cart(user_id=third_user.id, restaurant_id=restaurant.id)
    session.add(third_cart)
    session.flush()
    _assert_constraint(
        session,
        CartItem(cart_id=third_cart.id, dish_id="NOPE", quantity=1),
        "cart_items_dish_id_fkey",
    )

    index_names = {ix["name"] for ix in inspect(session.get_bind()).get_indexes("cart_items")}
    assert "ix_cart_items_dish_id" in index_names

    session.delete(other_cart)
    session.flush()
    assert session.get(CartItem, (other_cart.id, dish_b.id)) is None

    empty_restaurant = add_restaurant(session, "PR002", name="PG Empty Restaurant")
    fourth_user = _pg_user(session)
    session.add(Cart(user_id=fourth_user.id, restaurant_id=empty_restaurant.id))
    session.flush()
    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            session.delete(empty_restaurant)
            session.flush()
    assert failure.value.orig.diag.constraint_name == "carts_restaurant_id_fkey"

    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            session.delete(dish_a)
            session.flush()
    assert failure.value.orig.diag.constraint_name == "cart_items_dish_id_fkey"

    session.delete(user)
    session.flush()
    session.expire_all()
    assert session.get(Cart, cart_id) is None
    assert (
        session.scalar(
            select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart_id)
        )
        == 0
    )


@pytest.mark.postgres
def test_postgres_commerce_api_flow_and_isolation(postgres_client, postgres_session, monkeypatch):
    monkeypatch.setattr(restaurant_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(cart_service, "ist_now", lambda: OPEN_NOW)
    restaurant = add_restaurant(postgres_session, "PR101", name="PG Dosa", lat=12.98, lng=77.60)
    dish = add_dish(
        postgres_session,
        "PD101",
        "PR101",
        name="PG Dosa Dish",
        veg_type="veg",
        price_paise=12300,
        prep_minutes=11,
    )
    user_a = add_user(postgres_session, email=f"pg-commerce-{uuid.uuid4()}@example.invalid")
    user_b = add_user(postgres_session, email=f"pg-commerce-{uuid.uuid4()}@example.invalid")
    postgres_session.commit()
    headers_a = auth_headers(user_a.token)
    headers_b = auth_headers(user_b.token)

    search = postgres_client.get(
        "/api/v1/restaurants", params={"cuisine": "south indian"}, headers=headers_a
    )
    assert search.status_code == 200, search.text
    ids = [row["id"] for row in search.json()["results"]]
    assert restaurant.id in ids

    menu = postgres_client.get(f"/api/v1/restaurants/{restaurant.id}/menu", headers=headers_a)
    assert menu.status_code == 200, menu.text
    assert [item["id"] for item in menu.json()["dishes"]] == [dish.id]
    assert menu.json()["dishes"][0]["price_paise"] == 12300

    added = postgres_client.post(
        "/api/v1/cart/items",
        json={"dish_id": dish.id, "quantity": 2},
        headers=headers_a,
    )
    assert added.status_code == 200, added.text
    view = added.json()
    assert uuid.UUID(view["cart_id"]) != user_a.user_id
    assert view["items"][0]["line_total_paise"] == 24600
    assert view["subtotal_paise"] == 24600
    assert view["total_paise"] == 24600
    assert view["budget_paise"] == 1_000_000

    assert postgres_client.get("/api/v1/cart", headers=headers_b).json()["cart_id"] is None
    patched = postgres_client.patch(
        f"/api/v1/cart/items/{dish.id}", json={"quantity": 3}, headers=headers_a
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["subtotal_paise"] == 36900
    assert postgres_client.get("/api/v1/cart", headers=headers_a).json() == patched.json()

    removed = postgres_client.delete(f"/api/v1/cart/items/{dish.id}", headers=headers_a)
    assert removed.status_code == 200, removed.text
    assert removed.json()["cart_id"] is None


@pytest.mark.postgres
def test_postgres_concurrent_first_cart_same_dish_serializes_increments(postgres_test_engine):
    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"P{suffix}"
    did = f"D{suffix}"
    user_id = uuid.uuid4()
    worker_count = 4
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
            _add_concurrent_restaurant(setup, rid, did)
            setup.commit()
        barrier = Barrier(worker_count)

        def worker():
            barrier.wait(timeout=10)
            with Session(bind=postgres_test_engine) as session:
                session.execute(text("SET statement_timeout = '10s'"))
                view = cart_service.add_cart_item(session, user_id, did, 1, now=OPEN_NOW)
                return view["cart_id"]

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(worker) for _ in range(worker_count)]
            cart_ids = [future.result(timeout=30) for future in futures]

        assert len(set(cart_ids)) == 1
        with postgres_test_engine.connect() as observer:
            carts = observer.execute(
                select(Cart.id, Cart.user_id, Cart.restaurant_id).where(Cart.user_id == user_id)
            ).all()
            assert len(carts) == 1
            assert str(carts[0].id) == cart_ids[0]
            assert carts[0].id != user_id
            assert carts[0].restaurant_id == rid
            items = observer.execute(
                select(CartItem.dish_id, CartItem.quantity).where(CartItem.cart_id == carts[0].id)
            ).all()
            assert items == [(did, worker_count)]
    finally:
        _cleanup_concurrent(postgres_test_engine, user_id, [rid], [did])


@pytest.mark.postgres
def test_postgres_concurrent_first_cart_different_restaurants_keeps_one_restaurant(
    postgres_test_engine,
):
    suffix = uuid.uuid4().hex[:8].upper()
    rid_a, rid_b = f"A{suffix}", f"B{suffix}"
    did_a, did_b = f"E{suffix}", f"F{suffix}"
    user_id = uuid.uuid4()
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
            _add_concurrent_restaurant(setup, rid_a, did_a)
            _add_concurrent_restaurant(setup, rid_b, did_b)
            setup.commit()
        barrier = Barrier(2)

        def worker(dish_id):
            barrier.wait(timeout=10)
            with Session(bind=postgres_test_engine) as session:
                session.execute(text("SET statement_timeout = '10s'"))
                try:
                    view = cart_service.add_cart_item(session, user_id, dish_id, 1, now=OPEN_NOW)
                    return (
                        "ok",
                        view["cart_id"],
                        view["restaurant"]["id"],
                        view["items"][0]["dish_id"],
                    )
                except CommerceError as exc:
                    return ("error", exc.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(worker, did_a), pool.submit(worker, did_b)]
            outcomes = [future.result(timeout=30) for future in futures]

        successes = [outcome for outcome in outcomes if outcome[0] == "ok"]
        errors = [outcome for outcome in outcomes if outcome[0] == "error"]
        assert len(successes) == 1, outcomes
        assert len(errors) == 1 and errors[0][1] == "CART_RESTAURANT_MISMATCH", outcomes
        success = successes[0]
        with postgres_test_engine.connect() as observer:
            carts = observer.execute(
                select(Cart.id, Cart.restaurant_id).where(Cart.user_id == user_id)
            ).all()
            assert len(carts) == 1
            assert str(carts[0].id) == success[1]
            expected_rid = rid_a if success[3] == did_a else rid_b
            assert carts[0].restaurant_id == expected_rid
            items = observer.execute(
                select(CartItem.dish_id, CartItem.quantity).where(CartItem.cart_id == carts[0].id)
            ).all()
            assert items == [(success[3], 1)]
    finally:
        _cleanup_concurrent(postgres_test_engine, user_id, [rid_a, rid_b], [did_a, did_b])


@pytest.mark.postgres
def test_postgres_add_validates_dish_under_cart_lock(postgres_test_engine):
    """A quarantine committed while an add waits for the cart lock must be honored."""
    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"L{suffix}"
    did = f"M{suffix}"
    user_id = uuid.uuid4()
    app_name = f"twiggy_add_lock_{suffix}"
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
            _add_concurrent_restaurant(setup, rid, did)
            setup.commit()
        with Session(bind=postgres_test_engine) as initial:
            initial.execute(text("SET statement_timeout = '10s'"))
            initial_view = cart_service.add_cart_item(initial, user_id, did, 1, now=OPEN_NOW)
            original_cart_id = initial_view["cart_id"]

        def adder():
            with Session(bind=postgres_test_engine) as session:
                session.execute(text("SET statement_timeout = '10s'"))
                session.execute(
                    text("SELECT set_config('application_name', :app, false)"),
                    {"app": app_name},
                )
                try:
                    view = cart_service.add_cart_item(session, user_id, did, 1, now=OPEN_NOW)
                    return ("ok", view["items"][0]["quantity"])
                except CommerceError as exc:
                    return ("error", exc.status_code, exc.code)

        with ThreadPoolExecutor(max_workers=1) as pool:
            with Session(bind=postgres_test_engine) as locker:
                locker.execute(text("SET statement_timeout = '10s'"))
                locked_cart = locker.scalar(
                    select(Cart.id).where(Cart.user_id == user_id).with_for_update()
                )
                assert locked_cart is not None
                future = pool.submit(adder)
                _wait_for_lock_wait(postgres_test_engine, app_name)
                dish = locker.get(Dish, did)
                dish.is_quarantined = True
                dish.quarantine_reason = "concurrent quarantine"
                locker.commit()
                outcome = future.result(timeout=30)

        assert outcome == ("error", 409, "DISH_QUARANTINED"), outcome
        with postgres_test_engine.connect() as observer:
            carts = observer.execute(select(Cart.id).where(Cart.user_id == user_id)).all()
            assert [str(row.id) for row in carts] == [original_cart_id]
            items = observer.execute(
                select(CartItem.dish_id, CartItem.quantity).where(CartItem.cart_id == carts[0].id)
            ).all()
            assert items == [(did, 1)]
    finally:
        _cleanup_concurrent(postgres_test_engine, user_id, [rid], [did])


@pytest.mark.postgres
def test_postgres_add_vs_delete_last_item_retries_and_converges(postgres_test_engine, monkeypatch):
    """A last-item delete committed between upsert and lock must not yield a spurious 500."""
    suffix = uuid.uuid4().hex[:8].upper()
    rid = f"N{suffix}"
    did = f"P{suffix}"
    user_id = uuid.uuid4()
    upsert_seen = Event()
    delete_committed = Event()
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
            _add_concurrent_restaurant(setup, rid, did)
            setup.commit()
        with Session(bind=postgres_test_engine) as initial:
            initial.execute(text("SET statement_timeout = '10s'"))
            initial_view = cart_service.add_cart_item(initial, user_id, did, 1, now=OPEN_NOW)
            old_cart_id = initial_view["cart_id"]

        original_insert = cart_service._insert_cart_if_missing
        upserts = {"count": 0}

        def paused_insert(session, target_user_id, restaurant_id):
            original_insert(session, target_user_id, restaurant_id)
            upserts["count"] += 1
            if upserts["count"] == 1:
                upsert_seen.set()
                if not delete_committed.wait(timeout=10):
                    raise AssertionError("concurrent delete did not complete in time")

        monkeypatch.setattr(cart_service, "_insert_cart_if_missing", paused_insert)

        def adder():
            with Session(bind=postgres_test_engine) as session:
                session.execute(text("SET statement_timeout = '10s'"))
                try:
                    view = cart_service.add_cart_item(session, user_id, did, 1, now=OPEN_NOW)
                    return ("ok", view["cart_id"], view["items"][0]["quantity"])
                except CommerceError as exc:
                    return ("error", exc.status_code, exc.code)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(adder)
            try:
                assert upsert_seen.wait(timeout=10), "adder never reached the upsert"
                with Session(bind=postgres_test_engine) as deleter:
                    deleter.execute(text("SET statement_timeout = '10s'"))
                    locked_cart = deleter.scalar(
                        select(Cart.id).where(Cart.user_id == user_id).with_for_update()
                    )
                    assert str(locked_cart) == old_cart_id
                    deleter.execute(delete(CartItem).where(CartItem.cart_id == locked_cart))
                    deleter.execute(delete(Cart).where(Cart.id == locked_cart))
                    deleter.commit()
            finally:
                delete_committed.set()
            outcome = future.result(timeout=30)

        assert outcome[0] == "ok", outcome
        new_cart_id, quantity = outcome[1], outcome[2]
        assert new_cart_id != old_cart_id
        assert quantity == 1
        assert upserts["count"] == 2
        with postgres_test_engine.connect() as observer:
            carts = observer.execute(
                select(Cart.id, Cart.restaurant_id).where(Cart.user_id == user_id)
            ).all()
            assert [(str(row.id), row.restaurant_id) for row in carts] == [(new_cart_id, rid)]
            items = observer.execute(
                select(CartItem.dish_id, CartItem.quantity).where(CartItem.cart_id == carts[0].id)
            ).all()
            assert items == [(did, 1)]
    finally:
        delete_committed.set()
        _cleanup_concurrent(postgres_test_engine, user_id, [rid], [did])
