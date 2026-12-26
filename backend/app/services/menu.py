"""Menu candidate selection for Stage 1.

Filters dishes by:
- source availability (source_available=True) and not quarantined
- restaurant availability (source_available=True, is_open=True, and
  the current time inside open_hours, handling cross-midnight hours)
- optional city match
- diet rules (veg / eggetarian / jain / nonveg)
- independent allergen exclusion from the profile
"""

from datetime import datetime

from backend.app.models import KNOWN_ALLERGENS, Dish, DishAllergen, Restaurant
from backend.app.services.eta import IST


def validate_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError("profile must be a dict")
    allergens = profile.get("allergens")
    if not isinstance(allergens, list):
        raise ValueError("profile allergens must be a list")
    for a in allergens:
        if a not in KNOWN_ALLERGENS:
            raise ValueError(f"unknown profile allergen: {a!r}")
    diet = profile.get("diet")
    if diet is not None and diet not in ("veg", "eggetarian", "jain", "nonveg"):
        raise ValueError(f"invalid diet: {diet!r}")
    return profile


def parse_open_hours(open_hours, now):
    """Return True if `now` (datetime) falls within open_hours.

    Handles cross-midnight ranges such as "18:00-02:00". Raises ValueError (or
    TypeError/AttributeError for non-string values) on malformed input; callers
    that classify restaurants use ``closure_reason``, which fails closed.
    """
    start_s, end_s = open_hours.split("-")
    start = datetime.strptime(start_s, "%H:%M").time()
    end = datetime.strptime(end_s, "%H:%M").time()
    # Restaurant hours are stored as India-local wall-clock values. Keep naive
    # injected datetimes as IST for backwards-compatible tests; convert aware
    # datetimes so UTC or another caller timezone cannot shift availability.
    if now.tzinfo is not None and now.utcoffset() is not None:
        now = now.astimezone(IST)
    t = now.time()
    if start < end:
        return start <= t < end
    # cross-midnight: available from start until midnight, and from midnight until end
    return t >= start or t < end


def closure_reason(restaurant, now):
    """Return the authoritative restaurant availability reason, if any.

    Availability requires source availability, the open flag, and the current
    Asia/Kolkata time inside the half-open operating interval ``[open, close)``.
    Malformed or missing ``open_hours`` fails closed as ``invalid_open_hours``.
    """
    if not restaurant.source_available:
        return "unavailable"
    if not restaurant.is_open:
        return "temporarily_closed"
    try:
        is_open_now = parse_open_hours(restaurant.open_hours, now)
    except (AttributeError, TypeError, ValueError):
        return "invalid_open_hours"
    if not is_open_now:
        return "outside_open_hours"
    return None


def restaurant_available(restaurant, now):
    return closure_reason(restaurant, now) is None


def dish_available(dish):
    return bool(dish.source_available) and not bool(dish.is_quarantined)


def diet_allows_dish(diet, dish):
    if diet in (None, "nonveg"):
        return True
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if diet == "jain":
        return dish.veg_type == "veg" and bool(dish.jain_friendly)
    raise ValueError(f"invalid diet: {diet!r}")


def allergens_known(allergen_values):
    return all(value in KNOWN_ALLERGENS for value in allergen_values)


def dish_eligibility_error(dish, allergen_values, diet, excluded_allergens):
    """Return None when a dish is orderable for the profile, else an error code.

    Fails closed for unavailable or quarantined dishes and for unknown allergen
    values. Dietary restrictions and allergen exclusions are checked independently.
    """
    if not dish.source_available:
        return "DISH_UNAVAILABLE"
    if dish.is_quarantined:
        return "DISH_QUARANTINED"
    if not allergens_known(allergen_values):
        return "UNKNOWN_ALLERGEN_DATA"
    if not diet_allows_dish(diet, dish):
        return "DIET_CONFLICT"
    if set(allergen_values) & set(excluded_allergens):
        return "ALLERGEN_CONFLICT"
    return None


def get_candidate_dishes(session, profile, now):
    """Return a list of (dish, restaurant) tuples that pass all filters."""
    validate_profile(profile)
    diet = profile.get("diet")
    excluded = set(profile["allergens"])

    rows = (
        session.query(Dish, Restaurant).join(Restaurant, Dish.restaurant_id == Restaurant.id).all()
    )

    result = []
    for dish, rest in rows:
        # dish availability
        if not dish_available(dish):
            continue
        # restaurant availability (closed, unavailable, out-of-hours)
        if not restaurant_available(rest, now):
            continue
        # city filter
        if "city" in profile and rest.city != profile["city"]:
            continue
        # diet filter
        if not diet_allows_dish(diet, dish):
            continue
        # nonveg: no dish-type restriction (dietary preference)
        # allergen exclusion (independent)
        dish_allergens = session.query(DishAllergen).filter(DishAllergen.dish_id == dish.id).all()
        if any(a.allergen in excluded for a in dish_allergens):
            continue
        result.append((dish, rest))
    return result
