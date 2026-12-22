"""Shared builders for Stage 3 commerce tests (non-PostgreSQL and PostgreSQL)."""

from datetime import datetime
from types import SimpleNamespace

from backend.app.core.security import expiration, issue_token
from backend.app.models import (
    AuthToken,
    Dish,
    DishAllergen,
    Restaurant,
    User,
    UserProfile,
)
from backend.app.services.eta import IST
from backend.app.services.profiles import CITY_COORDINATES, persist_allergens

OPEN_NOW = datetime(2026, 12, 22, 12, 0, tzinfo=IST)
NIGHT_NOW = datetime(2026, 12, 22, 21, 0, tzinfo=IST)


def add_restaurant(
    session,
    rid="R001",
    *,
    city="Bengaluru",
    cuisine="South Indian",
    name=None,
    lat=None,
    lng=None,
    rating=4.0,
    open_hours="10:00-23:00",
    is_open=True,
    price_band=2,
    suspicious=False,
    source_available=True,
    description="A test restaurant description.",
):
    base_lat, base_lng = CITY_COORDINATES.get(city, (12.968014, 77.587095))
    if lat is None:
        lat = base_lat + 0.01
    if lng is None:
        lng = base_lng + 0.01
    restaurant = Restaurant(
        id=rid,
        name=name or f"Restaurant {rid}",
        city=city,
        cuisine=cuisine,
        description=description,
        lat=lat,
        lng=lng,
        rating=rating,
        open_hours=open_hours,
        is_open=is_open,
        price_band=price_band,
        suspicious=suspicious,
        source_available=source_available,
    )
    session.add(restaurant)
    session.flush()
    return restaurant


def add_dish(
    session,
    did="D0001",
    rid="R001",
    *,
    name=None,
    veg_type="veg",
    jain_friendly=False,
    spice_level=1,
    price_paise=10000,
    prep_minutes=10,
    rating=4.0,
    allergens=(),
    is_quarantined=False,
    source_available=True,
):
    dish = Dish(
        id=did,
        restaurant_id=rid,
        name=name or f"Dish {did}",
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=spice_level,
        price_paise=price_paise,
        prep_minutes=prep_minutes,
        rating=rating,
        is_quarantined=is_quarantined,
        quarantine_reason="test quarantine" if is_quarantined else None,
        source_available=source_available,
    )
    session.add(dish)
    session.flush()
    for allergen in allergens:
        session.add(DishAllergen(dish_id=did, allergen=allergen))
    session.flush()
    return dish


def add_user(
    session,
    *,
    email=None,
    city="Bengaluru",
    diet="nonveg",
    allergens=(),
    budget_paise=1_000_000,
    lat=None,
    lng=None,
    with_token=True,
):
    user = User(
        email=email,
        password_hash="test-hash" if email else None,
        account_status="active",
    )
    session.add(user)
    session.flush()
    base_lat, base_lng = CITY_COORDINATES[city]
    session.add(
        UserProfile(
            user_id=user.id,
            city=city,
            diet=diet,
            default_budget_paise=budget_paise,
            latitude=base_lat if lat is None else lat,
            longitude=base_lng if lng is None else lng,
        )
    )
    persist_allergens(session, user.id, list(allergens))
    raw = None
    if with_token:
        raw, digest = issue_token()
        session.add(AuthToken(user_id=user.id, token_hash=digest, expires_at=expiration(24)))
    session.commit()
    return SimpleNamespace(user_id=user.id, token=raw, email=email)


def auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


def assert_commerce_error(exc_info, status_code, code):
    error = exc_info.value
    assert error.status_code == status_code
    assert error.code == code
    payload = error.to_payload()
    assert set(payload) == {"detail"}
    assert set(payload["detail"]) == {"code", "message", "details"}
    assert isinstance(payload["detail"]["details"], dict)
    return error
