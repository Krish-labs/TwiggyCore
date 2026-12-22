import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from backend.app.models import (
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
    UserProfile,
)
from backend.app.services import carts as cart_service
from backend.app.services import orders as order_service
from backend.app.services.errors import CommerceError
from backend.app.services.profiles import (
    DeliveryDestination,
    delivery_destination_from_profile,
    load_orderable_profile,
)
from backend.tests.commerce_helpers import (
    OPEN_NOW,
    add_dish,
    add_user,
    assert_commerce_error,
)
from backend.tests.order_helpers import (
    AFTER_TTL,
    JUST_BEFORE_TTL,
    cart_row,
    make_user_and_cart,
    place,
    preview,
    seed_order_catalog,
    set_profile_budget,
    set_profile_destination,
)


def _count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_hash_is_deterministic_and_binds_cart_and_destination():
    dest = DeliveryDestination(
        city="Bengaluru",
        address="12 MG Road",
        latitude=Decimal("12.968014"),
        longitude=Decimal("77.587095"),
    )
    items_a = [
        {"dish_id": "D2", "quantity": 1, "unit_price_paise": 8000},
        {"dish_id": "D1", "quantity": 2, "unit_price_paise": 15000},
    ]
    items_b = list(reversed(items_a))
    cart_id = uuid.uuid4()
    user_id = uuid.uuid4()
    payload_a = order_service.build_canonical_payload(
        cart_id=cart_id,
        user_id=user_id,
        restaurant_id="R1",
        destination=dest,
        items=items_a,
        item_count=3,
        subtotal_paise=38000,
        total_paise=38000,
    )
    payload_b = order_service.build_canonical_payload(
        cart_id=cart_id,
        user_id=user_id,
        restaurant_id="R1",
        destination=dest,
        items=items_b,
        item_count=3,
        subtotal_paise=38000,
        total_paise=38000,
    )
    assert payload_a == payload_b
    assert payload_a["delivery"] == {
        "city": "Bengaluru",
        "address": "12 MG Road",
        "latitude_microdeg": 12968014,
        "longitude_microdeg": 77587095,
    }
    assert order_service.payload_hash(payload_a) == order_service.payload_hash(payload_b)
    changed_cart = dict(payload_a)
    changed_cart["cart_id"] = str(uuid.uuid4())
    assert order_service.payload_hash(changed_cart) != order_service.payload_hash(payload_a)
    changed_dest = dict(payload_a)
    changed_dest["delivery"] = dict(payload_a["delivery"], city="Mumbai")
    assert order_service.payload_hash(changed_dest) != order_service.payload_hash(payload_a)


def test_preview_creates_confirmation_bound_to_cart_destination_and_budget(session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=100000)
    cart_service.add_cart_item(session, user.user_id, "D1", 2, now=OPEN_NOW)
    cart = cart_row(session, user.user_id)
    profile = session.get(UserProfile, user.user_id)
    result = preview(session, user.user_id, per_request_budget_paise=50000)

    confirmation = session.scalar(select(OrderConfirmation))
    assert confirmation is not None
    assert confirmation.cart_id == cart.id
    assert confirmation.token_hash != result["confirmation_id"]
    assert len(confirmation.token_hash) == 64
    assert confirmation.cart_snapshot["cart_id"] == str(cart.id)
    assert confirmation.cart_snapshot["delivery"] == {
        "city": "Bengaluru",
        "address": profile.address,
        "latitude_microdeg": 12968014,
        "longitude_microdeg": 77587095,
    }
    assert result["cart_id"] == str(cart.id)
    assert result["delivery"]["city"] == "Bengaluru"
    assert result["delivery"]["latitude"] == pytest.approx(float(profile.latitude))
    assert result["effective_budget_paise"] == 50000
    assert result["profile_budget_paise"] == 100000
    assert result["per_request_budget_paise"] == 50000
    assert result["subtotal_paise"] == 20000
    assert result["total_paise"] == 20000
    assert result["requires_high_value_confirmation"] is False
    assert confirmation.effective_budget_paise == 50000
    assert confirmation.requires_high_value_confirmation is False
    assert confirmation.consumed_at is None
    assert result["expires_in_seconds"] == 900


def test_preview_effective_budget_min_never_raises_profile_budget(session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=100000)
    cart_service.add_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    result = preview(session, user.user_id, per_request_budget_paise=500000)
    assert result["effective_budget_paise"] == 100000
    assert result["profile_budget_paise"] == 100000

    with pytest.raises(CommerceError) as failure:
        preview(session, user.user_id, per_request_budget_paise=5000)
    assert_commerce_error(failure, 409, "BUDGET_EXCEEDED")
    assert failure.value.details["budget_paise"] == 5000


def test_preview_rejects_invalid_budget_and_empty_cart(session):
    seed_order_catalog(session)
    user = add_user(session)
    with pytest.raises(CommerceError) as failure:
        preview(session, user.user_id)
    assert_commerce_error(failure, 409, "CART_EMPTY")
    cart_service.add_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    with pytest.raises(CommerceError) as failure:
        preview(session, user.user_id, per_request_budget_paise=0)
    assert_commerce_error(failure, 422, "INVALID_BUDGET")


def test_place_creates_order_and_items_and_clears_cart(session):
    user = make_user_and_cart(session, budget_paise=100000)
    preview_result = preview(session, user.user_id)
    order = place(session, user.user_id, preview_result["confirmation_id"])
    assert order["status"] == "PLACED"
    assert order["cart_id"] == preview_result["cart_id"]
    assert order["restaurant"]["id"] == "R1"
    assert order["items"][0]["dish_name" if False else "name"] == "Plain Dosa"
    assert order["items"][0]["quantity"] == 2
    assert order["items"][0]["unit_price_paise"] == 10000
    assert order["items"][0]["line_total_paise"] == 20000
    assert order["total_paise"] == 20000
    assert order["delivery"]["city"] == "Bengaluru"
    assert _count(session, Order) == 1
    assert _count(session, OrderItem) == 1
    confirmation = session.scalar(select(OrderConfirmation))
    assert confirmation.consumed_at is not None
    assert cart_row(session, user.user_id) is None
    assert _count(session, CartItem) == 0


def test_missing_unknown_and_other_user_confirmation_rejected(session):
    user_a = make_user_and_cart(session)
    user_b = add_user(session)
    with pytest.raises(CommerceError) as failure:
        place(session, user_a.user_id, "")
    assert_commerce_error(failure, 422, "INVALID_CONFIRMATION")
    with pytest.raises(CommerceError) as failure:
        place(session, user_a.user_id, "does-not-exist")
    assert_commerce_error(failure, 404, "CONFIRMATION_NOT_FOUND")

    preview_result = preview(session, user_a.user_id)
    with pytest.raises(CommerceError) as failure:
        place(session, user_b.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 404, "CONFIRMATION_NOT_FOUND")
    assert _count(session, Order) == 0
    confirmation = session.scalar(select(OrderConfirmation))
    assert confirmation.consumed_at is None
    assert place(session, user_a.user_id, preview_result["confirmation_id"])["status"] == "PLACED"


def test_confirmation_expiry_boundary(session):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"], now=AFTER_TTL)
    assert_commerce_error(failure, 409, "CONFIRMATION_EXPIRED")
    assert _count(session, Order) == 0
    order = place(session, user.user_id, preview_result["confirmation_id"], now=JUST_BEFORE_TTL)
    assert order["status"] == "PLACED"


def test_idempotent_replay_returns_existing_order(session):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    first = place(session, user.user_id, preview_result["confirmation_id"])
    second = place(session, user.user_id, preview_result["confirmation_id"], now=AFTER_TTL)
    assert second["order_id"] == first["order_id"]
    assert _count(session, Order) == 1
    assert _count(session, OrderItem) == 1


def test_cart_modification_invalidates_confirmation(session):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    cart_service.update_cart_item(session, user.user_id, "D1", 3, now=OPEN_NOW)
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "CART_CHANGED")
    assert _count(session, Order) == 0


def test_deleted_and_recreated_identical_cart_rejected(session):
    user = make_user_and_cart(session)
    original_cart = cart_row(session, user.user_id)
    preview_result = preview(session, user.user_id)
    cart_service.delete_cart_item(session, user.user_id, "D1", now=OPEN_NOW)
    assert cart_row(session, user.user_id) is None
    cart_service.add_cart_item(session, user.user_id, "D1", 2, now=OPEN_NOW)
    replacement_cart = cart_row(session, user.user_id)
    assert replacement_cart.id != original_cart.id
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "CART_CHANGED")
    assert failure.value.details["reason"] == "cart_replaced"
    assert _count(session, Order) == 0
    new_preview = preview(session, user.user_id)
    assert new_preview["cart_id"] == str(replacement_cart.id)
    assert place(session, user.user_id, new_preview["confirmation_id"])["status"] == "PLACED"


def test_price_change_after_preview_rejected(session):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    dish = session.get(Dish, "D1")
    dish.price_paise = 12000
    session.commit()
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "PRICE_CHANGED")
    assert failure.value.details["changed_dish_ids"] == ["D1"]
    assert _count(session, Order) == 0


def test_restaurant_closure_and_dish_availability_after_preview(session):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    restaurant = session.get(Restaurant, "R1")
    restaurant.is_open = False
    session.commit()
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "RESTAURANT_CLOSED")
    restaurant.is_open = True
    restaurant.open_hours = "13:00-23:00"
    session.commit()
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "RESTAURANT_CLOSED")
    restaurant.source_available = False
    session.commit()
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "RESTAURANT_UNAVAILABLE")
    restaurant.source_available = True
    restaurant.open_hours = "10:00-23:00"
    dish = session.get(Dish, "D1")
    dish.source_available = False
    session.commit()
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "DISH_UNAVAILABLE")
    dish.source_available = True
    dish.is_quarantined = True
    session.commit()
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "DISH_QUARANTINED")


def test_allergen_diet_and_unknown_allergen_validation(session):
    seed_order_catalog(session)
    user = add_user(session, allergens=("dairy",), diet="veg")
    cart_service.add_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    dish = session.get(Dish, "D1")
    dish.veg_type = "nonveg"
    session.commit()
    with pytest.raises(CommerceError) as failure:
        preview(session, user.user_id)
    assert_commerce_error(failure, 409, "DIET_CONFLICT")
    dish.veg_type = "veg"
    session.commit()
    from backend.app.models import DishAllergen

    session.add(DishAllergen(dish_id="D1", allergen="dairy"))
    session.commit()
    with pytest.raises(CommerceError) as failure:
        preview(session, user.user_id)
    assert_commerce_error(failure, 409, "ALLERGEN_CONFLICT")


def test_unknown_allergen_data_rejected_at_preview(session, monkeypatch):
    from backend.app.services import carts as cart_module

    user = make_user_and_cart(session)
    monkeypatch.setattr(
        cart_module, "dish_eligibility_error", lambda *args, **kwargs: "UNKNOWN_ALLERGEN_DATA"
    )
    with pytest.raises(CommerceError) as failure:
        preview(session, user.user_id)
    assert_commerce_error(failure, 409, "UNKNOWN_ALLERGEN_DATA")


def test_budget_profile_increase_and_decrease_after_preview(session):
    user = make_user_and_cart(session, budget_paise=30000)
    preview_result = preview(session, user.user_id)
    assert preview_result["effective_budget_paise"] == 30000
    set_profile_budget(session, user.user_id, 50000)
    order = place(session, user.user_id, preview_result["confirmation_id"])
    assert order["effective_budget_paise"] == 30000

    user_two = add_user(session, budget_paise=50000)
    cart_service.add_cart_item(session, user_two.user_id, "D1", 3, now=OPEN_NOW)
    preview_two = preview(session, user_two.user_id)
    assert preview_two["effective_budget_paise"] == 50000
    set_profile_budget(session, user_two.user_id, 20000)
    with pytest.raises(CommerceError) as failure:
        place(session, user_two.user_id, preview_two["confirmation_id"])
    assert_commerce_error(failure, 409, "BUDGET_EXCEEDED")
    assert failure.value.details["budget_paise"] == 20000
    assert _count(session, Order) == 1


def test_high_value_order_requires_and_records_acknowledgement(session):
    user = make_user_and_cart(session, dish_id="DHV", quantity=1, budget_paise=1_000_000)
    preview_result = preview(session, user.user_id)
    assert preview_result["requires_high_value_confirmation"] is True
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED")
    assert _count(session, Order) == 0
    order = place(
        session,
        user.user_id,
        preview_result["confirmation_id"],
        acknowledge_high_value=True,
    )
    assert order["high_value_acknowledged"] is True
    assert order["requires_high_value_confirmation"] is True
    row = session.scalar(select(Order))
    assert row.high_value_acknowledged is True
    assert row.high_value_acknowledged_at is not None

    # Exactly 200000 paise does not require acknowledgement.
    user_two = add_user(session, budget_paise=1_000_000)
    add_dish(
        session,
        "D2000",
        "R1",
        name="Exactly 2000",
        veg_type="veg",
        price_paise=200000,
        prep_minutes=5,
    )
    session.commit()
    cart_service.add_cart_item(session, user_two.user_id, "D2000", 1, now=OPEN_NOW)
    preview_two = preview(session, user_two.user_id)
    assert preview_two["requires_high_value_confirmation"] is False
    order_two = place(session, user_two.user_id, preview_two["confirmation_id"])
    assert order_two["high_value_acknowledged"] is False


def test_acknowledgement_bound_to_changed_total_is_rejected(session):
    user = make_user_and_cart(session, dish_id="DHV", quantity=1)
    preview_result = preview(session, user.user_id)
    cart_service.add_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    with pytest.raises(CommerceError) as failure:
        place(
            session,
            user.user_id,
            preview_result["confirmation_id"],
            acknowledge_high_value=True,
        )
    assert_commerce_error(failure, 409, "CART_CHANGED")
    assert _count(session, Order) == 0


@pytest.mark.parametrize(
    "change, field",
    [
        ({"address": "99 New Street"}, "address"),
        ({"city": "Mumbai"}, "city"),
        ({"lat": Decimal("12.970001")}, "latitude"),
        ({"lng": Decimal("77.590001")}, "longitude"),
    ],
)
def test_changed_delivery_destination_rejected(session, change, field):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    set_profile_destination(session, user.user_id, **change)
    with pytest.raises(CommerceError) as failure:
        place(session, user.user_id, preview_result["confirmation_id"])
    assert_commerce_error(failure, 409, "DELIVERY_DETAILS_CHANGED")
    assert failure.value.details["changed_fields"] == [field]
    assert _count(session, Order) == 0
    new_preview = preview(session, user.user_id)
    assert place(session, user.user_id, new_preview["confirmation_id"])["status"] == "PLACED"


def test_profile_snapshot_uses_single_consistent_destination_values(session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=100000)
    cart_service.add_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    profile = load_orderable_profile(session, user.user_id)
    destination = delivery_destination_from_profile(profile)
    row = session.get(UserProfile, user.user_id)
    assert destination.city == row.city
    assert destination.address == row.address
    assert destination.latitude == Decimal(str(row.latitude)).quantize(Decimal("0.000001"))
    assert destination.longitude == Decimal(str(row.longitude)).quantize(Decimal("0.000001"))
    assert profile.default_budget_paise == row.default_budget_paise


def test_order_snapshot_preserved_after_catalog_changes(session):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)
    order = place(session, user.user_id, preview_result["confirmation_id"])
    dish = session.get(Dish, "D1")
    dish.name = "Changed Name"
    dish.price_paise = 99999
    restaurant = session.get(Restaurant, "R1")
    restaurant.name = "Changed Restaurant"
    session.commit()
    fetched = order_service.get_order(session, user.user_id, order["order_id"])
    assert fetched["items"][0]["name"] == "Plain Dosa"
    assert fetched["items"][0]["unit_price_paise"] == 10000
    assert fetched["items"][0]["line_total_paise"] == 20000
    assert fetched["total_paise"] == 20000
    assert fetched["restaurant"]["name"] == "Alpha Dosa"


def test_order_detail_list_track_cancel_and_isolation(session):
    user = make_user_and_cart(session)
    other = add_user(session)
    confirmation = preview(session, user.user_id)["confirmation_id"]
    placed = place(session, user.user_id, confirmation)
    oid = placed["order_id"]

    assert order_service.list_orders(session, user.user_id)["count"] == 1
    assert order_service.list_orders(session, other.user_id)["count"] == 0
    assert order_service.get_order(session, user.user_id, oid)["order_id"] == oid
    for service_call in (
        lambda: order_service.get_order(session, other.user_id, oid),
        lambda: order_service.track_order(session, other.user_id, oid),
        lambda: order_service.cancel_order(session, other.user_id, oid),
    ):
        with pytest.raises(CommerceError) as failure:
            service_call()
        assert_commerce_error(failure, 404, "ORDER_NOT_FOUND")

    tracked = order_service.track_order(session, user.user_id, oid, now=OPEN_NOW)
    assert tracked["previous_status"] == "PLACED"
    assert tracked["advanced"] is True
    assert tracked["order"]["status"] == "ACCEPTED"
    cancelled = order_service.cancel_order(session, user.user_id, oid, now=OPEN_NOW)
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["cancelled_at"] is not None
    repeat_cancel = order_service.cancel_order(session, user.user_id, oid, now=OPEN_NOW)
    assert repeat_cancel["status"] == "CANCELLED"
    no_advance = order_service.track_order(session, user.user_id, oid, now=OPEN_NOW)
    assert no_advance["advanced"] is False
    assert no_advance["order"]["status"] == "CANCELLED"


def test_cancel_from_placed_and_preparing_rejected(session):
    user = make_user_and_cart(session)
    first_order_id = place(
        session, user.user_id, preview(session, user.user_id)["confirmation_id"]
    )["order_id"]
    cancelled = order_service.cancel_order(session, user.user_id, first_order_id, now=OPEN_NOW)
    assert cancelled["status"] == "CANCELLED"

    user_two = add_user(session)
    cart_service.add_cart_item(session, user_two.user_id, "D1", 1, now=OPEN_NOW)
    second_order_id = place(
        session,
        user_two.user_id,
        preview(session, user_two.user_id)["confirmation_id"],
    )["order_id"]
    order_service.track_order(session, user_two.user_id, second_order_id, now=OPEN_NOW)
    order_service.track_order(session, user_two.user_id, second_order_id, now=OPEN_NOW)
    with pytest.raises(CommerceError) as failure:
        order_service.cancel_order(session, user_two.user_id, second_order_id, now=OPEN_NOW)
    assert_commerce_error(failure, 409, "ORDER_NOT_CANCELLABLE")


def test_lifecycle_progression_and_invalid_cancel(session):
    user = make_user_and_cart(session)
    oid = place(session, user.user_id, preview(session, user.user_id)["confirmation_id"])[
        "order_id"
    ]
    expected = ["ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    for status in expected:
        result = order_service.track_order(session, user.user_id, oid, now=OPEN_NOW)
        assert result["order"]["status"] == status
    terminal = order_service.track_order(session, user.user_id, oid, now=OPEN_NOW)
    assert terminal["advanced"] is False
    with pytest.raises(CommerceError) as failure:
        order_service.cancel_order(session, user.user_id, oid, now=OPEN_NOW)
    assert_commerce_error(failure, 409, "ORDER_NOT_CANCELLABLE")


def test_rollback_on_failure_leaves_no_order_and_confirmation_unconsumed(session, monkeypatch):
    user = make_user_and_cart(session)
    preview_result = preview(session, user.user_id)

    class BoomOrderItem:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("forced order item failure")

    monkeypatch.setattr(order_service, "OrderItem", BoomOrderItem)
    with pytest.raises(RuntimeError):
        place(session, user.user_id, preview_result["confirmation_id"])
    assert _count(session, Order) == 0
    assert _count(session, OrderItem) == 0
    confirmation = session.scalar(select(OrderConfirmation))
    assert confirmation.consumed_at is None
    assert cart_row(session, user.user_id) is not None
    assert _count(session, CartItem) == 1


def test_purge_deletes_only_expired_unconsumed_confirmations(session):
    user = make_user_and_cart(session)
    expired_preview = preview(session, user.user_id)
    cart_service.update_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    consumed_preview = preview(session, user.user_id)
    place(session, user.user_id, consumed_preview["confirmation_id"])
    # Recreate an active/expired unconsumed confirmation for another user.
    user_two = add_user(session)
    cart_service.add_cart_item(session, user_two.user_id, "D1", 1, now=OPEN_NOW)
    active_preview = preview(session, user_two.user_id, now=OPEN_NOW + timedelta(minutes=10))

    deleted = order_service.purge_expired_confirmations(session, now=AFTER_TTL)
    assert deleted == 1
    remaining = session.scalars(select(OrderConfirmation)).all()
    by_hash = {row.token_hash: row for row in remaining}
    assert order_confirmation_hash(expired_preview) not in by_hash
    assert order_confirmation_hash(consumed_preview) in by_hash
    assert order_confirmation_hash(active_preview) in by_hash
    assert session.scalar(select(OrderConfirmation).filter_by(consumed_at=None)).token_hash == (
        order_confirmation_hash(active_preview)
    )


def order_confirmation_hash(preview_result):
    from backend.app.core.security import token_hash

    return token_hash(preview_result["confirmation_id"])
