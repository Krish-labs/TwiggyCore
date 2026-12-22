"""Restaurant search and menu retrieval (Stage 3).

Guardrails live here so the REST API and the future MCP server share one
implementation. Responses never include restaurant descriptions, and restaurant
and dish display text is sanitized.
"""

import math

from backend.app.models import Dish, DishAllergen, Restaurant
from backend.app.services.errors import CommerceError
from backend.app.services.eta import delivery_eta_minutes, haversine_km, ist_now, travel_minutes
from backend.app.services.menu import (
    allergens_known,
    closure_reason,
    dish_eligibility_error,
)
from backend.app.services.profiles import load_orderable_profile
from backend.app.services.text_safety import sanitize_display_text


def _invalid_filter(field):
    raise CommerceError(422, "INVALID_FILTER", "Invalid search filter", {"field": field})


def _validate_search_filters(*, cuisine, vegetarian, max_price_band, min_rating, max_eta_minutes):
    """Service-layer mirror of the REST query constraints for non-REST callers."""
    if cuisine is not None and (not isinstance(cuisine, str) or not 1 <= len(cuisine) <= 100):
        _invalid_filter("cuisine")
    if not isinstance(vegetarian, bool):
        _invalid_filter("vegetarian")
    if max_price_band is not None and (
        isinstance(max_price_band, bool)
        or not isinstance(max_price_band, int)
        or not 1 <= max_price_band <= 4
    ):
        _invalid_filter("max_price_band")
    if min_rating is not None and (
        isinstance(min_rating, bool)
        or not isinstance(min_rating, (int, float))
        or not math.isfinite(min_rating)
        or not 0 <= min_rating <= 5
    ):
        _invalid_filter("min_rating")
    if max_eta_minutes is not None and (
        isinstance(max_eta_minutes, bool)
        or not isinstance(max_eta_minutes, int)
        or max_eta_minutes < 1
    ):
        _invalid_filter("max_eta_minutes")


def _load_dishes_by_restaurant(session, restaurant_ids):
    """Return {restaurant_id: [(dish, sorted_allergen_list), ...]} ordered by dish id."""
    ids = list(restaurant_ids)
    if not ids:
        return {}
    dishes = session.query(Dish).filter(Dish.restaurant_id.in_(ids)).order_by(Dish.id).all()
    allergens_by_dish = {}
    rows = (
        session.query(DishAllergen)
        .join(Dish, DishAllergen.dish_id == Dish.id)
        .filter(Dish.restaurant_id.in_(ids))
        .order_by(DishAllergen.dish_id, DishAllergen.allergen)
        .all()
    )
    for row in rows:
        allergens_by_dish.setdefault(row.dish_id, []).append(row.allergen)
    grouped = {}
    for dish in dishes:
        grouped.setdefault(dish.restaurant_id, []).append(
            (dish, allergens_by_dish.get(dish.id, []))
        )
    return grouped


def _available_dish_preps(dishes_with_allergens):
    """Prep minutes of dishes that are available, non-quarantined and allergen-safe."""
    preps = []
    for dish, allergens in dishes_with_allergens:
        if dish.source_available and not dish.is_quarantined and allergens_known(allergens):
            preps.append(int(dish.prep_minutes))
    return preps


def _has_vegetarian_dishes(dishes_with_allergens):
    return any(
        dish.source_available and not dish.is_quarantined and dish.veg_type == "veg"
        for dish, _allergens in dishes_with_allergens
    )


def search_restaurants(
    session,
    user_id,
    *,
    cuisine=None,
    vegetarian=False,
    max_price_band=None,
    min_rating=None,
    max_eta_minutes=None,
    now=None,
):
    _validate_search_filters(
        cuisine=cuisine,
        vegetarian=vegetarian,
        max_price_band=max_price_band,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
    )
    profile = load_orderable_profile(session, user_id)
    current = now or ist_now()
    restaurants = (
        session.query(Restaurant)
        .filter(Restaurant.city == profile.city, Restaurant.source_available.is_(True))
        .all()
    )
    dishes_by_restaurant = _load_dishes_by_restaurant(session, [r.id for r in restaurants])
    wanted_cuisine = cuisine.strip().casefold() if isinstance(cuisine, str) else None

    results = []
    for restaurant in restaurants:
        if not restaurant.source_available:
            continue
        if closure_reason(restaurant, current) is not None:
            continue
        if wanted_cuisine is not None and restaurant.cuisine.casefold() != wanted_cuisine:
            continue
        if max_price_band is not None and int(restaurant.price_band) > max_price_band:
            continue
        if min_rating is not None and float(restaurant.rating) < float(min_rating):
            continue

        dishes = dishes_by_restaurant.get(restaurant.id, [])
        has_eligible_dish = any(
            dish_eligibility_error(dish, allergens, profile.diet, profile.allergens) is None
            for dish, allergens in dishes
        )
        if not has_eligible_dish:
            continue
        has_vegetarian = _has_vegetarian_dishes(dishes)
        if vegetarian and not has_vegetarian:
            continue
        preps = _available_dish_preps(dishes)
        if not preps:
            continue
        prep_minutes = min(preps)
        distance_km = haversine_km(
            profile.latitude, profile.longitude, restaurant.lat, restaurant.lng
        )
        travel = travel_minutes(distance_km)
        eta = delivery_eta_minutes(prep_minutes, distance_km)
        if max_eta_minutes is not None and eta > max_eta_minutes:
            continue

        results.append(
            {
                "id": restaurant.id,
                "name": sanitize_display_text(restaurant.name),
                "city": restaurant.city,
                "cuisine": sanitize_display_text(restaurant.cuisine),
                "price_band": int(restaurant.price_band),
                "rating": float(restaurant.rating),
                "open_hours": restaurant.open_hours,
                "has_vegetarian_dishes": has_vegetarian,
                "accepting_orders": True,
                "distance_km": round(distance_km, 2),
                "travel_minutes": travel,
                "prep_minutes": prep_minutes,
                "eta_minutes": eta,
            }
        )

    results.sort(key=lambda item: (-item["rating"], item["id"]))
    return {"city": profile.city, "count": len(results), "results": results}


def get_restaurant_menu(session, user_id, restaurant_id, *, now=None):
    profile = load_orderable_profile(session, user_id)
    current = now or ist_now()
    restaurant = session.get(Restaurant, restaurant_id)
    if restaurant is None or not restaurant.source_available:
        raise CommerceError(404, "RESTAURANT_NOT_FOUND", "Restaurant not found")

    distance_km = haversine_km(profile.latitude, profile.longitude, restaurant.lat, restaurant.lng)
    travel = travel_minutes(distance_km)
    reason = closure_reason(restaurant, current)

    dishes = _load_dishes_by_restaurant(session, [restaurant.id]).get(restaurant.id, [])
    menu_items = []
    for dish, allergens in dishes:
        if dish_eligibility_error(dish, allergens, profile.diet, profile.allergens) is not None:
            continue
        menu_items.append(
            {
                "id": dish.id,
                "name": sanitize_display_text(dish.name),
                "veg_type": dish.veg_type,
                "jain_friendly": bool(dish.jain_friendly),
                "spice_level": int(dish.spice_level),
                "price_paise": int(dish.price_paise),
                "prep_minutes": int(dish.prep_minutes),
                "rating": float(dish.rating),
                "allergens": sorted(allergens),
                "eta_minutes": delivery_eta_minutes(int(dish.prep_minutes), distance_km),
            }
        )

    preps = _available_dish_preps(dishes)
    restaurant_eta = delivery_eta_minutes(min(preps), distance_km) if preps else None
    return {
        "restaurant": {
            "id": restaurant.id,
            "name": sanitize_display_text(restaurant.name),
            "city": restaurant.city,
            "cuisine": sanitize_display_text(restaurant.cuisine),
            "price_band": int(restaurant.price_band),
            "rating": float(restaurant.rating),
            "open_hours": restaurant.open_hours,
            "accepting_orders": reason is None,
            "closure_reason": reason,
            "distance_km": round(distance_km, 2),
            "travel_minutes": travel,
            "eta_minutes": restaurant_eta,
        },
        "profile": {
            "diet": profile.diet,
            "allergens": sorted(profile.allergens),
        },
        "dishes": menu_items,
    }
