"""Shared builders for Stage 4 order tests."""

from datetime import timedelta

from backend.app.models import Cart, UserProfile
from backend.app.services import carts as cart_service
from backend.app.services import orders as order_service
from backend.tests.commerce_helpers import (
    OPEN_NOW,
    add_dish,
    add_restaurant,
    add_user,
)

AFTER_TTL = OPEN_NOW + timedelta(minutes=order_service.CONFIRMATION_TTL_MINUTES)
JUST_BEFORE_TTL = AFTER_TTL - timedelta(seconds=1)


def seed_order_catalog(session, *, restaurant_id="R1"):
    add_restaurant(
        session,
        restaurant_id,
        name="Alpha Dosa",
        cuisine="South Indian",
        lat=12.98,
        lng=77.60,
    )
    add_dish(
        session,
        "D1",
        restaurant_id,
        name="Plain Dosa",
        veg_type="veg",
        price_paise=10000,
        prep_minutes=10,
    )
    add_dish(
        session,
        "D2",
        restaurant_id,
        name="Chicken Curry",
        veg_type="nonveg",
        price_paise=20000,
        prep_minutes=20,
    )
    add_dish(
        session,
        "DHV",
        restaurant_id,
        name="Catering Platter",
        veg_type="veg",
        price_paise=250000,
        prep_minutes=15,
    )


def make_user_and_cart(
    session,
    *,
    dish_id="D1",
    quantity=2,
    budget_paise=1_000_000,
    users=None,
):
    if users is None:
        users = {}
    seed_order_catalog(session)
    user = add_user(session, budget_paise=budget_paise)
    cart_service.add_cart_item(session, user.user_id, dish_id, quantity, now=OPEN_NOW)
    return user


def preview(session, user_id, **kwargs):
    kwargs.setdefault("now", OPEN_NOW)
    return order_service.preview_order(session, user_id, **kwargs)


def place(session, user_id, confirmation_id, **kwargs):
    kwargs.setdefault("now", OPEN_NOW)
    return order_service.place_order(session, user_id, confirmation_id, **kwargs)


def set_profile_budget(session, user_id, budget_paise):
    profile = session.get(UserProfile, user_id)
    profile.default_budget_paise = budget_paise
    session.commit()


def set_profile_destination(session, user_id, *, city=None, address="__keep__", lat=None, lng=None):
    profile = session.get(UserProfile, user_id)
    if city is not None:
        profile.city = city
    if address != "__keep__":
        profile.address = address
    if lat is not None:
        profile.latitude = lat
    if lng is not None:
        profile.longitude = lng
    session.commit()


def cart_row(session, user_id):
    from sqlalchemy import select

    return session.scalar(select(Cart).where(Cart.user_id == user_id))
