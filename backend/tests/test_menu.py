import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest

from backend.app.models import Dish, DishAllergen, Restaurant
from backend.app.services.menu import get_candidate_dishes, parse_open_hours, validate_profile


def add_restaurant(session, rid, city="Bengaluru", open_hours="10:00-23:00", is_open=True):
    r = Restaurant(
        id=rid,
        name=rid,
        city=city,
        cuisine="Test",
        description="d",
        lat=13.0,
        lng=77.0,
        rating=4.0,
        open_hours=open_hours,
        is_open=is_open,
        price_band=1,
        suspicious=False,
        source_available=True,
    )
    session.add(r)
    return r


def add_dish(
    session,
    did,
    rid,
    veg_type="veg",
    jain_friendly=False,
    allergens=None,
    is_quarantined=False,
    source_available=True,
    price=100,
    prep=10,
    rating=4.0,
    spice=1,
):
    d = Dish(
        id=did,
        restaurant_id=rid,
        name=did,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        spice_level=spice,
        price_paise=price * 100,
        prep_minutes=prep,
        rating=rating,
        is_quarantined=is_quarantined,
        quarantine_reason="test" if is_quarantined else None,
        source_available=source_available,
    )
    session.add(d)
    for a in allergens or []:
        session.add(DishAllergen(dish_id=did, allergen=a))
    return d


@pytest.fixture
def menu_data(session):
    add_restaurant(session, "R001")
    add_restaurant(session, "R900", city="Mumbai", open_hours="18:00-02:00")
    add_restaurant(session, "R901", city="Delhi", is_open=False)
    add_dish(session, "D0001", "R001")
    add_dish(session, "D0002", "R001", veg_type="egg", allergens=["egg"])
    add_dish(session, "D0003", "R001", veg_type="veg", jain_friendly=True)
    add_dish(session, "D0004", "R001", allergens=["peanut"])
    add_dish(session, "D0005", "R001", is_quarantined=True)
    add_dish(session, "D0006", "R001", source_available=False)
    add_dish(session, "D0007", "R900")
    add_dish(session, "D0008", "R901")
    session.commit()


NOW = datetime(2026, 12, 21, 12, 0, 0)


def test_parse_open_hours_cross_midnight():
    assert parse_open_hours("18:00-02:00", datetime(2026, 12, 21, 23, 30)) is True
    assert parse_open_hours("18:00-02:00", datetime(2026, 12, 21, 12, 0)) is False
    assert parse_open_hours("10:00-23:00", datetime(2026, 12, 21, 12, 0)) is True
    assert parse_open_hours("10:00-23:00", datetime(2026, 12, 21, 23, 0)) is False


def test_veg_filter(menu_data, session):
    rows = get_candidate_dishes(session, {"diet": "veg", "allergens": []}, NOW)
    got = sorted(d.id for d, r in rows)
    assert got == ["D0001", "D0003", "D0004"]


def test_eggetarian_filter(menu_data, session):
    rows = get_candidate_dishes(session, {"diet": "eggetarian", "allergens": []}, NOW)
    got = sorted(d.id for d, r in rows)
    assert got == ["D0001", "D0002", "D0003", "D0004"]


def test_jain_filter(menu_data, session):
    rows = get_candidate_dishes(session, {"diet": "jain", "allergens": []}, NOW)
    got = sorted(d.id for d, r in rows)
    assert got == ["D0003"]


def test_nonveg_allows_all(menu_data, session):
    rows = get_candidate_dishes(session, {"diet": "nonveg", "allergens": []}, NOW)
    got = sorted(d.id for d, r in rows)
    assert got == ["D0001", "D0002", "D0003", "D0004"]


def test_allergen_exclusion(menu_data, session):
    rows = get_candidate_dishes(session, {"diet": "veg", "allergens": ["egg", "peanut"]}, NOW)
    got = sorted(d.id for d, r in rows)
    assert got == ["D0001", "D0003"]


def test_invalid_profile_allergen():
    with pytest.raises(ValueError):
        validate_profile({"diet": "veg", "allergens": ["peanuts"]})


def test_get_candidate_dishes_fails_closed_for_unresolved_allergen(menu_data, session):
    with pytest.raises(ValueError, match="unknown profile allergen"):
        get_candidate_dishes(session, {"diet": "veg", "allergens": ["unknown-food"]}, NOW)


def test_cross_midnight_availability(menu_data, session):
    now = datetime(2026, 12, 21, 23, 30)
    rows = get_candidate_dishes(session, {"diet": "veg", "allergens": []}, now)
    got = sorted(d.id for d, r in rows)
    assert "D0007" in got
    now = datetime(2026, 12, 21, 12, 0)
    rows = get_candidate_dishes(session, {"diet": "veg", "allergens": []}, now)
    got = sorted(d.id for d, r in rows)
    assert "D0007" not in got


def test_closed_and_unavailable_excluded(menu_data, session):
    rows = get_candidate_dishes(session, {"diet": "nonveg", "allergens": []}, NOW)
    got = sorted(d.id for d, r in rows)
    assert "D0008" not in got
    assert "D0006" not in got
    assert "D0005" not in got
