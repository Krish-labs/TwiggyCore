import uuid
from datetime import datetime

import pytest
from sqlalchemy import func, select

from backend.app.models import (
    Cart,
    CartItem,
    Dish,
    DishAllergen,
    Restaurant,
    User,
    UserProfile,
    UserProfileAllergenInput,
    UserProfileAllergenMatch,
)
from backend.app.services import carts as cart_service
from backend.app.services import restaurants as restaurant_service
from backend.app.services.errors import CommerceError
from backend.app.services.eta import haversine_km, travel_minutes
from backend.tests.commerce_helpers import (
    NIGHT_NOW,
    OPEN_NOW,
    add_dish,
    add_restaurant,
    add_user,
    assert_commerce_error,
)

CART_KEYS = {
    "cart_id",
    "restaurant",
    "items",
    "item_count",
    "subtotal_paise",
    "total_paise",
    "eta_minutes",
    "budget_paise",
}
CART_RESTAURANT_KEYS = {
    "id",
    "name",
    "city",
    "cuisine",
    "is_accepting_orders",
    "closure_reason",
    "distance_km",
    "travel_minutes",
}
CART_ITEM_KEYS = {
    "dish_id",
    "name",
    "quantity",
    "unit_price_paise",
    "line_total_paise",
    "veg_type",
    "jain_friendly",
    "allergens",
    "prep_minutes",
    "eta_minutes",
}


@pytest.fixture
def cart_data(session):
    add_restaurant(session, "R1", name="Alpha Dosa", cuisine="South Indian", lat=12.98, lng=77.60)
    add_dish(
        session, "D1", "R1", name="Plain Dosa", veg_type="veg", price_paise=10000, prep_minutes=10
    )
    add_dish(
        session,
        "D2",
        "R1",
        name="Chicken Curry",
        veg_type="nonveg",
        price_paise=20000,
        prep_minutes=25,
    )
    add_dish(
        session,
        "D3",
        "R1",
        name="Peanut Chaat",
        veg_type="veg",
        price_paise=5000,
        prep_minutes=5,
        allergens=["peanut"],
    )
    add_dish(
        session,
        "D4",
        "R1",
        name="Jain Thali",
        veg_type="veg",
        jain_friendly=True,
        price_paise=15000,
        prep_minutes=12,
        allergens=["dairy"],
    )
    add_dish(
        session,
        "D5",
        "R1",
        name="Quarantined Dish",
        veg_type="veg",
        price_paise=1000,
        prep_minutes=5,
        is_quarantined=True,
    )
    add_dish(
        session,
        "D6",
        "R1",
        name="Unavailable Dish",
        veg_type="veg",
        price_paise=1000,
        prep_minutes=5,
        source_available=False,
    )
    add_dish(
        session,
        "D7",
        "R1",
        name="Egg Bhurji",
        veg_type="egg",
        price_paise=7000,
        prep_minutes=12,
        allergens=["egg"],
    )
    add_restaurant(session, "R2", name="Beta Wok", cuisine="Chinese", lat=12.99, lng=77.61)
    add_dish(session, "E1", "R2", name="Noodles", veg_type="veg", price_paise=8000, prep_minutes=15)
    add_restaurant(session, "R3", name="Closed Place", is_open=False)
    add_dish(session, "F1", "R3", name="Closed Dish")
    add_restaurant(session, "R4", city="Mumbai", name="Mumbai Place", lat=19.05, lng=72.88)
    add_dish(
        session, "G1", "R4", name="Mumbai Thali", veg_type="veg", price_paise=12000, prep_minutes=30
    )
    add_restaurant(session, "R5", name="Unavailable Place", source_available=False)
    add_dish(session, "H1", "R5", name="Unavailable Restaurant Dish")
    add_restaurant(session, "R6", name="Evening Place", open_hours="18:00-02:00")
    add_dish(
        session, "I1", "R6", name="Evening Snack", veg_type="veg", price_paise=9000, prep_minutes=14
    )
    session.commit()
    return session


def _travel(session, user_id, rid):
    profile = session.get(UserProfile, user_id)
    restaurant = session.get(Restaurant, rid)
    distance = haversine_km(
        float(profile.latitude), float(profile.longitude), restaurant.lat, restaurant.lng
    )
    return round(distance, 2), travel_minutes(distance)


def _cart_row(session, user_id):
    return session.scalar(select(Cart).where(Cart.user_id == user_id))


def test_empty_cart_view_shape(cart_data):
    user = add_user(cart_data, budget_paise=50000)
    view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert set(view) == CART_KEYS
    assert view == {
        "cart_id": None,
        "restaurant": None,
        "items": [],
        "item_count": 0,
        "subtotal_paise": 0,
        "total_paise": 0,
        "eta_minutes": None,
        "budget_paise": 50000,
    }


def test_add_creates_cart_with_uuid_and_recomputes_prices(cart_data):
    user = add_user(cart_data)
    view = cart_service.add_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW)
    assert set(view) == CART_KEYS
    cart_uuid = uuid.UUID(view["cart_id"])
    assert cart_uuid != user.user_id
    assert view["restaurant"]["id"] == "R1"
    assert set(view["restaurant"]) == CART_RESTAURANT_KEYS
    assert view["restaurant"]["city"] == "Bengaluru"
    assert view["restaurant"]["cuisine"] == "South Indian"
    assert view["restaurant"]["is_accepting_orders"] is True
    assert view["restaurant"]["closure_reason"] is None
    distance, travel = _travel(cart_data, user.user_id, "R1")
    assert view["restaurant"]["distance_km"] == distance
    assert view["restaurant"]["travel_minutes"] == travel

    assert len(view["items"]) == 1
    item = view["items"][0]
    assert set(item) == CART_ITEM_KEYS
    assert item == {
        "dish_id": "D1",
        "name": "Plain Dosa",
        "quantity": 2,
        "unit_price_paise": 10000,
        "line_total_paise": 20000,
        "veg_type": "veg",
        "jain_friendly": False,
        "allergens": [],
        "prep_minutes": 10,
        "eta_minutes": 10 + travel,
    }
    assert view["item_count"] == 2
    assert view["subtotal_paise"] == 20000
    assert view["total_paise"] == 20000
    assert view["eta_minutes"] == 10 + travel
    assert view["budget_paise"] == 1_000_000

    row = _cart_row(cart_data, user.user_id)
    assert row.id == cart_uuid
    assert row.restaurant_id == "R1"
    assert row.user_id == user.user_id
    stored_item = cart_data.get(CartItem, (row.id, "D1"))
    assert stored_item.quantity == 2


def test_add_existing_dish_increments_quantity(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW)
    view = cart_service.add_cart_item(cart_data, user.user_id, "D1", 3, now=OPEN_NOW)
    assert len(view["items"]) == 1
    assert view["items"][0]["quantity"] == 5
    assert view["items"][0]["line_total_paise"] == 50000
    assert view["item_count"] == 5
    assert view["subtotal_paise"] == 50000
    assert view["total_paise"] == 50000


def test_add_second_restaurant_is_rejected_and_cart_unchanged(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "E1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "CART_RESTAURANT_MISMATCH")
    assert error.details == {"cart_restaurant_id": "R1", "requested_restaurant_id": "R2"}
    view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert [item["dish_id"] for item in view["items"]] == ["D1"]
    assert cart_data.scalar(select(func.count()).select_from(Cart)) == 1
    assert cart_data.scalar(select(func.count()).select_from(CartItem)) == 1


def test_cross_city_add_uses_profile_coordinates_and_returns_restaurant_city(cart_data):
    user = add_user(cart_data)
    view = cart_service.add_cart_item(cart_data, user.user_id, "G1", 1, now=OPEN_NOW)
    distance, travel = _travel(cart_data, user.user_id, "R4")
    assert view["restaurant"]["city"] == "Mumbai"
    assert view["restaurant"]["distance_km"] == distance
    assert view["restaurant"]["travel_minutes"] == travel
    assert view["items"][0]["eta_minutes"] == 30 + travel
    assert view["eta_minutes"] == 30 + travel
    assert view["subtotal_paise"] == 12000


def test_closed_unavailable_and_out_of_hours_restaurants_are_rejected(cart_data):
    user = add_user(cart_data)
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "F1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "RESTAURANT_CLOSED")
    assert error.details == {"restaurant_id": "R3", "closure_reason": "temporarily_closed"}

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "H1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "RESTAURANT_UNAVAILABLE")
    assert error.details == {"restaurant_id": "R5"}

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "I1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "RESTAURANT_CLOSED")
    assert error.details == {"restaurant_id": "R6", "closure_reason": "outside_open_hours"}
    assert _cart_row(cart_data, user.user_id) is None

    view = cart_service.add_cart_item(cart_data, user.user_id, "I1", 1, now=NIGHT_NOW)
    assert view["items"][0]["dish_id"] == "I1"
    assert view["restaurant"]["is_accepting_orders"] is True


def test_dish_guardrail_errors(cart_data):
    user = add_user(cart_data)
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "NOPE", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "DISH_NOT_FOUND")

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "D5", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "DISH_QUARANTINED")

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "D6", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "DISH_UNAVAILABLE")
    assert _cart_row(cart_data, user.user_id) is None

    veg = add_user(cart_data, diet="veg")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, veg.user_id, "D2", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "DIET_CONFLICT")
    assert _cart_row(cart_data, veg.user_id) is None

    jain = add_user(cart_data, diet="jain")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, jain.user_id, "D1", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "DIET_CONFLICT")
    jain_view = cart_service.add_cart_item(cart_data, jain.user_id, "D4", 1, now=OPEN_NOW)
    assert jain_view["items"][0]["dish_id"] == "D4"

    egg = add_user(cart_data, diet="eggetarian")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, egg.user_id, "D2", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "DIET_CONFLICT")
    egg_view = cart_service.add_cart_item(cart_data, egg.user_id, "D7", 1, now=OPEN_NOW)
    assert egg_view["items"][0]["dish_id"] == "D7"

    peanut = add_user(cart_data, allergens=["peanut"])
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, peanut.user_id, "D3", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "ALLERGEN_CONFLICT")
    assert error.details == {"dish_id": "D3", "conflicting_allergens": ["peanut"]}
    assert _cart_row(cart_data, peanut.user_id) is None
    peanut_view = cart_service.add_cart_item(cart_data, peanut.user_id, "D4", 1, now=OPEN_NOW)
    assert peanut_view["items"][0]["allergens"] == ["dairy"]


def test_add_quantity_limit_and_increment_overflow(cart_data):
    user = add_user(cart_data, budget_paise=5_000_000)
    view = cart_service.add_cart_item(cart_data, user.user_id, "D1", 99, now=OPEN_NOW)
    assert view["items"][0]["quantity"] == 99
    assert view["item_count"] == 99
    assert view["subtotal_paise"] == 990000
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "QUANTITY_LIMIT_EXCEEDED")
    assert error.details == {
        "dish_id": "D1",
        "current_quantity": 99,
        "requested_increment": 1,
        "max_quantity": 99,
    }
    assert (
        cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)["items"][0]["quantity"] == 99
    )

    other = add_user(cart_data, budget_paise=5_000_000)
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, other.user_id, "D1", 100, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "QUANTITY_LIMIT_EXCEEDED")
    assert _cart_row(cart_data, other.user_id) is None

    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, user.user_id, "D1", 100, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "QUANTITY_LIMIT_EXCEEDED")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, user.user_id, "D1", 0, now=OPEN_NOW)
    assert_commerce_error(exc_info, 422, "INVALID_QUANTITY")


def test_quantity_validation_errors_are_structured(cart_data):
    user = add_user(cart_data)
    for invalid in (0, -1, True, "2", 1.5, None):
        with pytest.raises(CommerceError) as exc_info:
            cart_service.add_cart_item(cart_data, user.user_id, "D1", invalid, now=OPEN_NOW)
        error = assert_commerce_error(exc_info, 422, "INVALID_QUANTITY")
        assert error.details == {"min_quantity": 1, "max_quantity": 99}
    assert _cart_row(cart_data, user.user_id) is None

    cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    for invalid in (0, True, "2"):
        with pytest.raises(CommerceError) as exc_info:
            cart_service.update_cart_item(cart_data, user.user_id, "D1", invalid, now=OPEN_NOW)
        assert_commerce_error(exc_info, 422, "INVALID_QUANTITY")


def test_budget_guardrail_add_and_patch(cart_data):
    user = add_user(cart_data, budget_paise=25000)
    view = cart_service.add_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW)
    assert view["subtotal_paise"] == 20000
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "BUDGET_EXCEEDED")
    assert error.details == {
        "budget_paise": 25000,
        "attempted_total_paise": 30000,
        "current_total_paise": 20000,
    }
    unchanged = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert unchanged["items"][0]["quantity"] == 2
    assert unchanged["subtotal_paise"] == 20000

    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, user.user_id, "D1", 3, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "BUDGET_EXCEEDED")
    assert error.details == {
        "budget_paise": 25000,
        "attempted_total_paise": 30000,
        "current_total_paise": 20000,
    }
    assert (
        cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)["items"][0]["quantity"] == 2
    )
    lowered = cart_service.update_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    assert lowered["subtotal_paise"] == 10000

    exact = add_user(cart_data, budget_paise=20000)
    exact_view = cart_service.add_cart_item(cart_data, exact.user_id, "D1", 2, now=OPEN_NOW)
    assert exact_view["subtotal_paise"] == 20000
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, exact.user_id, "D1", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "BUDGET_EXCEEDED")


def test_patch_sets_absolute_quantity_and_missing_item_is_404(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    view = cart_service.update_cart_item(cart_data, user.user_id, "D1", 4, now=OPEN_NOW)
    assert view["items"][0]["quantity"] == 4
    assert view["item_count"] == 4
    assert view["subtotal_paise"] == 40000
    assert view["items"][0]["line_total_paise"] == 40000

    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, user.user_id, "E1", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, user.user_id, "ZZZ", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")

    no_cart = add_user(cart_data)
    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, no_cart.user_id, "D1", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.delete_cart_item(cart_data, no_cart.user_id, "D1", now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")


def test_patch_revalidates_restaurant_and_dish(cart_data):
    closed_user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, closed_user.user_id, "D1", 1, now=OPEN_NOW)
    restaurant = cart_data.get(Restaurant, "R1")
    restaurant.is_open = False
    cart_data.commit()
    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, closed_user.user_id, "D1", 2, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "RESTAURANT_CLOSED")
    assert error.details == {"restaurant_id": "R1", "closure_reason": "temporarily_closed"}
    assert (
        cart_service.view_cart(cart_data, closed_user.user_id, now=OPEN_NOW)["items"][0]["quantity"]
        == 1
    )
    cleaned = cart_service.delete_cart_item(cart_data, closed_user.user_id, "D1", now=OPEN_NOW)
    assert cleaned["cart_id"] is None
    restaurant.is_open = True
    cart_data.commit()

    quarantined_user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, quarantined_user.user_id, "D1", 1, now=OPEN_NOW)
    dish_row = cart_data.get(Dish, "D1")
    dish_row.is_quarantined = True
    cart_data.commit()
    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, quarantined_user.user_id, "D1", 2, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "DISH_QUARANTINED")
    dish_row.is_quarantined = False
    cart_data.commit()

    peanut_user = add_user(cart_data, allergens=["peanut"])
    cart_service.add_cart_item(cart_data, peanut_user.user_id, "D4", 1, now=OPEN_NOW)
    cart_data.add(DishAllergen(dish_id="D4", allergen="peanut"))
    cart_data.commit()
    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, peanut_user.user_id, "D4", 2, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "ALLERGEN_CONFLICT")


def test_delete_removes_item_and_last_delete_removes_cart(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    cart_service.add_cart_item(cart_data, user.user_id, "D2", 2, now=OPEN_NOW)
    distance, travel = _travel(cart_data, user.user_id, "R1")
    view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    items = view["items"]
    assert [item["dish_id"] for item in items] == ["D1", "D2"]
    assert items[0]["eta_minutes"] == 10 + travel
    assert items[1]["eta_minutes"] == 25 + travel
    assert view["eta_minutes"] == 25 + travel
    assert view["item_count"] == 3
    assert view["subtotal_paise"] == 50000
    assert view["total_paise"] == 50000
    cart_id = view["cart_id"]

    after_first = cart_service.delete_cart_item(cart_data, user.user_id, "D1", now=OPEN_NOW)
    assert after_first["cart_id"] == cart_id
    assert [item["dish_id"] for item in after_first["items"]] == ["D2"]
    assert after_first["item_count"] == 2
    assert after_first["subtotal_paise"] == 40000
    assert after_first["eta_minutes"] == 25 + travel
    assert _cart_row(cart_data, user.user_id) is not None

    empty = cart_service.delete_cart_item(cart_data, user.user_id, "D2", now=OPEN_NOW)
    assert empty == {
        "cart_id": None,
        "restaurant": None,
        "items": [],
        "item_count": 0,
        "subtotal_paise": 0,
        "total_paise": 0,
        "eta_minutes": None,
        "budget_paise": 1_000_000,
    }
    assert _cart_row(cart_data, user.user_id) is None
    assert cart_data.scalar(select(func.count()).select_from(CartItem)) == 0

    with pytest.raises(CommerceError) as exc_info:
        cart_service.delete_cart_item(cart_data, user.user_id, "D2", now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")


def test_prices_are_recomputed_from_database(cart_data):
    user = add_user(cart_data, budget_paise=30000)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW)
    dish = cart_data.get(Dish, "D1")
    dish.price_paise = 12000
    cart_data.commit()
    view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert view["items"][0]["unit_price_paise"] == 12000
    assert view["items"][0]["line_total_paise"] == 24000
    assert view["subtotal_paise"] == 24000
    assert view["total_paise"] == 24000

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "BUDGET_EXCEEDED")
    assert error.details == {
        "budget_paise": 30000,
        "attempted_total_paise": 36000,
        "current_total_paise": 24000,
    }

    dish.price_paise = 8000
    cart_data.commit()
    assert cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)["subtotal_paise"] == 16000
    view = cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    assert view["items"][0]["quantity"] == 3
    assert view["subtotal_paise"] == 24000


def test_cart_isolation_between_users(cart_data):
    user_a = add_user(cart_data)
    user_b = add_user(cart_data)
    view_a = cart_service.add_cart_item(cart_data, user_a.user_id, "D1", 1, now=OPEN_NOW)
    assert cart_service.view_cart(cart_data, user_b.user_id, now=OPEN_NOW)["cart_id"] is None

    view_b = cart_service.add_cart_item(cart_data, user_b.user_id, "E1", 1, now=OPEN_NOW)
    assert view_a["cart_id"] != view_b["cart_id"]
    assert view_b["restaurant"]["id"] == "R2"
    assert [item["dish_id"] for item in view_b["items"]] == ["E1"]
    assert [
        item["dish_id"]
        for item in cart_service.view_cart(cart_data, user_a.user_id, now=OPEN_NOW)["items"]
    ] == ["D1"]

    with pytest.raises(CommerceError) as exc_info:
        cart_service.update_cart_item(cart_data, user_b.user_id, "D1", 2, now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.delete_cart_item(cart_data, user_b.user_id, "D1", now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")

    rows = cart_data.scalars(select(Cart).order_by(Cart.user_id)).all()
    assert len(rows) == 2
    assert {row.user_id for row in rows} == {user_a.user_id, user_b.user_id}
    assert {row.id for row in rows} == {uuid.UUID(view_a["cart_id"]), uuid.UUID(view_b["cart_id"])}


def test_unresolved_allergen_matrix(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    cart_data.add(
        UserProfileAllergenInput(
            user_id=user.user_id,
            raw_value="mystery",
            normalized_value="mystery",
            resolution_status="unresolved",
            input_ordinal=0,
        )
    )
    cart_data.commit()

    view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert [item["dish_id"] for item in view["items"]] == ["D1"]
    for call in (
        lambda: cart_service.add_cart_item(cart_data, user.user_id, "D2", 1, now=OPEN_NOW),
        lambda: cart_service.update_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW),
    ):
        with pytest.raises(CommerceError) as exc_info:
            call()
        assert_commerce_error(exc_info, 409, "PROFILE_ALLERGEN_UNRESOLVED")
    assert (
        cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)["items"][0]["quantity"] == 1
    )
    cleaned = cart_service.delete_cart_item(cart_data, user.user_id, "D1", now=OPEN_NOW)
    assert cleaned["cart_id"] is None
    assert _cart_row(cart_data, user.user_id) is None

    unresolved = add_user(cart_data, allergens=["mystery"])
    empty = cart_service.view_cart(cart_data, unresolved.user_id, now=OPEN_NOW)
    assert empty["cart_id"] is None and empty["budget_paise"] == 1_000_000
    with pytest.raises(CommerceError) as exc_info:
        cart_service.delete_cart_item(cart_data, unresolved.user_id, "D1", now=OPEN_NOW)
    assert_commerce_error(exc_info, 404, "CART_ITEM_NOT_FOUND")
    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, unresolved.user_id, "D1", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 409, "PROFILE_ALLERGEN_UNRESOLVED")


def test_inconsistent_and_missing_profile_behavior(cart_data):
    user = add_user(cart_data, with_token=False)
    row = UserProfileAllergenInput(
        user_id=user.user_id,
        raw_value="mystery",
        normalized_value="mystery",
        resolution_status="unresolved",
        input_ordinal=0,
    )
    cart_data.add(row)
    cart_data.flush()
    cart_data.add(UserProfileAllergenMatch(input_id=row.id, canonical_allergen="peanut"))
    cart_data.commit()
    assert cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)["cart_id"] is None
    for call in (
        lambda: cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW),
        lambda: cart_service.update_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW),
        lambda: restaurant_service.search_restaurants(cart_data, user.user_id, now=OPEN_NOW),
        lambda: restaurant_service.get_restaurant_menu(cart_data, user.user_id, "R1", now=OPEN_NOW),
    ):
        with pytest.raises(CommerceError) as exc_info:
            call()
        assert_commerce_error(exc_info, 500, "PROFILE_INCONSISTENT")

    ghost = User(account_status="active")
    cart_data.add(ghost)
    cart_data.commit()
    ghost_id = ghost.id
    for call in (
        lambda: cart_service.view_cart(cart_data, ghost_id, now=OPEN_NOW),
        lambda: cart_service.add_cart_item(cart_data, ghost_id, "D1", 1, now=OPEN_NOW),
        lambda: cart_service.delete_cart_item(cart_data, ghost_id, "D1", now=OPEN_NOW),
    ):
        with pytest.raises(CommerceError) as exc_info:
            call()
        assert_commerce_error(exc_info, 500, "PROFILE_INCONSISTENT")


def test_cart_view_reflects_restaurant_closure_and_unavailability(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "I1", 1, now=NIGHT_NOW)
    late_view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert late_view["restaurant"]["is_accepting_orders"] is False
    assert late_view["restaurant"]["closure_reason"] == "outside_open_hours"
    assert [item["dish_id"] for item in late_view["items"]] == ["I1"]

    restaurant = cart_data.get(Restaurant, "R6")
    restaurant.is_open = False
    cart_data.commit()
    closed = cart_service.view_cart(cart_data, user.user_id, now=NIGHT_NOW)
    assert closed["restaurant"]["is_accepting_orders"] is False
    assert closed["restaurant"]["closure_reason"] == "temporarily_closed"

    restaurant.is_open = True
    restaurant.source_available = False
    cart_data.commit()
    gone = cart_service.view_cart(cart_data, user.user_id, now=NIGHT_NOW)
    assert gone["restaurant"]["is_accepting_orders"] is False
    assert gone["restaurant"]["closure_reason"] == "unavailable"
    assert [item["dish_id"] for item in gone["items"]] == ["I1"]
    emptied = cart_service.delete_cart_item(cart_data, user.user_id, "I1", now=NIGHT_NOW)
    assert emptied["cart_id"] is None


def test_delete_refreshes_cart_updated_at_when_items_remain(cart_data):
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    cart_service.add_cart_item(cart_data, user.user_id, "D2", 1, now=OPEN_NOW)
    row = _cart_row(cart_data, user.user_id)
    row.updated_at = datetime(2000, 1, 1)
    cart_data.commit()

    cart_service.delete_cart_item(cart_data, user.user_id, "D1", now=OPEN_NOW)
    cart_data.expire_all()
    refreshed = _cart_row(cart_data, user.user_id)
    assert refreshed is not None
    assert refreshed.updated_at > datetime(2000, 1, 1)


def test_malformed_open_hours_fails_closed_in_cart(cart_data):
    add_restaurant(cart_data, "R7", name="Bad Hours", open_hours="10:00-23:00")
    add_dish(cart_data, "DB", "R7", name="Bad Hours Dish")
    cart_data.commit()
    user = add_user(cart_data)
    cart_service.add_cart_item(cart_data, user.user_id, "DB", 1, now=OPEN_NOW)
    restaurant = cart_data.get(Restaurant, "R7")
    restaurant.open_hours = "10:00-25:99"
    cart_data.commit()

    view = cart_service.view_cart(cart_data, user.user_id, now=OPEN_NOW)
    assert view["restaurant"]["is_accepting_orders"] is False
    assert view["restaurant"]["closure_reason"] == "invalid_open_hours"

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "DB", 1, now=OPEN_NOW)
    error = assert_commerce_error(exc_info, 409, "RESTAURANT_CLOSED")
    assert error.details == {"restaurant_id": "R7", "closure_reason": "invalid_open_hours"}


def test_add_rolls_back_after_exhausting_cart_create_retries(cart_data, monkeypatch):
    user = add_user(cart_data)
    original_insert = cart_service._insert_cart_if_missing
    original_load_cart = cart_service._load_cart
    attempts = {"upserts": 0}

    def counting_insert(session, user_id, restaurant_id):
        attempts["upserts"] += 1
        return original_insert(session, user_id, restaurant_id)

    def never_locked(session, user_id, *, lock=False):
        if lock:
            return None
        return original_load_cart(session, user_id, lock=lock)

    monkeypatch.setattr(cart_service, "_insert_cart_if_missing", counting_insert)
    monkeypatch.setattr(cart_service, "_load_cart", never_locked)

    with pytest.raises(CommerceError) as exc_info:
        cart_service.add_cart_item(cart_data, user.user_id, "D1", 1, now=OPEN_NOW)
    assert_commerce_error(exc_info, 500, "CART_INCONSISTENT")
    assert attempts["upserts"] == cart_service._CART_CREATE_MAX_ATTEMPTS == 5
    assert _cart_row(cart_data, user.user_id) is None


def test_money_fields_are_integers(cart_data):
    user = add_user(cart_data)
    view = cart_service.add_cart_item(cart_data, user.user_id, "D1", 2, now=OPEN_NOW)
    assert type(view["subtotal_paise"]) is int
    assert type(view["total_paise"]) is int
    assert type(view["budget_paise"]) is int
    item = view["items"][0]
    assert type(item["unit_price_paise"]) is int
    assert type(item["line_total_paise"]) is int
    assert view["subtotal_paise"] == view["total_paise"]
