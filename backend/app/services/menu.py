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

from backend.app.models import Dish, DishAllergen, KNOWN_ALLERGENS, Restaurant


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

    Handles cross-midnight ranges such as "18:00-02:00".
    """
    start_s, end_s = open_hours.split("-")
    start = datetime.strptime(start_s, "%H:%M").time()
    end = datetime.strptime(end_s, "%H:%M").time()
    t = now.time()
    if start < end:
        return start <= t < end
    # cross-midnight: available from start until midnight, and from midnight until end
    return t >= start or t < end


def restaurant_available(restaurant, now):
    if not restaurant.is_open:
        return False
    return parse_open_hours(restaurant.open_hours, now)


def get_candidate_dishes(session, profile, now):
    """Return a list of (dish, restaurant) tuples that pass all filters."""
    validate_profile(profile)
    diet = profile.get("diet")
    excluded = set(profile["allergens"])

    rows = session.query(Dish, Restaurant).join(
        Restaurant, Dish.restaurant_id == Restaurant.id
    ).all()

    result = []
    for dish, rest in rows:
        # dish availability
        if not dish.source_available or dish.is_quarantined:
            continue
        # restaurant availability (closed, unavailable, out-of-hours)
        if not restaurant_available(rest, now):
            continue
        # city filter
        if "city" in profile and rest.city != profile["city"]:
            continue
        # diet filter
        if diet == "veg" and dish.veg_type != "veg":
            continue
        if diet == "eggetarian" and dish.veg_type not in ("veg", "egg"):
            continue
        if diet == "jain" and not (dish.veg_type == "veg" and dish.jain_friendly):
            continue
        # nonveg: no dish-type restriction (dietary preference)
        # allergen exclusion (independent)
        dish_allergens = session.query(DishAllergen).filter(
            DishAllergen.dish_id == dish.id
        ).all()
        if any(a.allergen in excluded for a in dish_allergens):
            continue
        result.append((dish, rest))
    return result
