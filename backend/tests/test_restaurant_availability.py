from datetime import datetime, timezone

import pytest

from backend.app.models import Restaurant
from backend.app.services import carts, orders
from backend.app.services.errors import CommerceError
from backend.app.services.eta import IST
from backend.app.services.restaurants import search_restaurants
from backend.tests.commerce_helpers import add_dish, add_restaurant, add_user


def _restaurant_with_cart(session):
    restaurant = add_restaurant(
        session,
        "R017",
        city="Pune",
        name="Masala Kitchen 17",
        is_open=True,
        source_available=True,
        open_hours="10:00-23:00",
    )
    add_dish(session, "D017", restaurant.id, price_paise=10000)
    user = add_user(session, city="Pune", budget_paise=100000)
    carts.add_cart_item(
        session,
        user.user_id,
        "D017",
        1,
        now=datetime(2026, 12, 22, 12, 0, tzinfo=IST),
    )
    return user


@pytest.mark.parametrize(
    ("hour", "minute", "accepting"),
    [
        (9, 59, False),
        (10, 0, True),
        (12, 30, True),
        (23, 0, False),
        (23, 1, False),
    ],
    ids=["before-opening", "at-opening", "during-hours", "at-closing", "after-closing"],
)
def test_search_and_order_preview_share_ist_availability_rule(session, hour, minute, accepting):
    user = _restaurant_with_cart(session)
    now = datetime(2026, 12, 22, hour, minute, tzinfo=IST)

    search = search_restaurants(session, user.user_id, now=now)
    restaurant_ids = [row["id"] for row in search["results"]]
    assert ("R017" in restaurant_ids) is accepting
    if accepting:
        card = next(row for row in search["results"] if row["id"] == "R017")
        assert card["accepting_orders"] is True
        assert orders.preview_order(session, user.user_id, now=now)["item_count"] == 1
    else:
        with pytest.raises(CommerceError) as failure:
            orders.preview_order(session, user.user_id, now=now)
        assert failure.value.code == "RESTAURANT_CLOSED"


@pytest.mark.parametrize(
    ("is_open", "source_available", "expected_code"),
    [(False, True, "RESTAURANT_CLOSED"), (True, False, "RESTAURANT_UNAVAILABLE")],
    ids=["closed-flag", "source-unavailable"],
)
def test_search_and_preview_reject_closed_or_unavailable_restaurant(
    session, is_open, source_available, expected_code
):
    user = _restaurant_with_cart(session)
    restaurant = session.get(Restaurant, "R017")
    restaurant.is_open = is_open
    restaurant.source_available = source_available
    session.flush()
    now = datetime(2026, 12, 22, 12, 0, tzinfo=IST)

    search = search_restaurants(session, user.user_id, now=now)
    assert "R017" not in [row["id"] for row in search["results"]]
    with pytest.raises(CommerceError) as failure:
        orders.preview_order(session, user.user_id, now=now)
    assert failure.value.code == expected_code


def test_aware_clock_is_normalized_to_pune_local_time(session):
    user = _restaurant_with_cart(session)
    # 06:30 UTC is 12:00 in Pune; it must be treated as within 10:00-23:00.
    now = datetime(2026, 12, 22, 6, 30, tzinfo=timezone.utc)

    search = search_restaurants(session, user.user_id, now=now)
    assert "R017" in [row["id"] for row in search["results"]]
    assert orders.preview_order(session, user.user_id, now=now)["item_count"] == 1
