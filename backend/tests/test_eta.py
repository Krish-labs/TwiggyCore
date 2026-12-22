from datetime import timedelta

import pytest

from backend.app.services.eta import (
    EARTH_RADIUS_KM,
    MINUTES_PER_KM,
    TRAVEL_SPEED_KMH,
    delivery_eta_minutes,
    haversine_km,
    ist_now,
    travel_minutes,
)
from backend.app.services.profiles import CITY_COORDINATES


def test_formula_constants_are_the_approved_values():
    assert EARTH_RADIUS_KM == 6371.0
    assert TRAVEL_SPEED_KMH == 20.0
    assert MINUTES_PER_KM == 3.0


def test_haversine_zero_and_symmetry():
    assert haversine_km(12.9, 77.5, 12.9, 77.5) == 0.0
    forward = haversine_km(12.9, 77.5, 13.0, 77.6)
    backward = haversine_km(13.0, 77.6, 12.9, 77.5)
    assert forward == pytest.approx(backward, rel=0, abs=1e-12)


def test_bengaluru_centre_to_r001_anchor():
    lat, lng = CITY_COORDINATES["Bengaluru"]
    distance = haversine_km(lat, lng, 13.04221, 77.61355)
    assert distance == pytest.approx(8.7339, abs=0.001)
    assert round(distance, 2) == 8.73
    assert travel_minutes(distance) == 27
    assert delivery_eta_minutes(10, distance) == 37


@pytest.mark.parametrize(
    "distance, expected",
    [(0.0, 0), (0.1, 1), (1.0, 3), (1.01, 4), (8.733914219208282, 27)],
)
def test_travel_minutes_use_ceiling_on_unrounded_distance(distance, expected):
    assert travel_minutes(distance) == expected


def test_delivery_eta_adds_prep_to_travel():
    assert delivery_eta_minutes(15, 2.0) == 21
    assert delivery_eta_minutes(0, 0.0) == 0


def test_negative_distance_is_rejected():
    with pytest.raises(ValueError):
        travel_minutes(-0.1)


def test_ist_clock_offset():
    now = ist_now()
    assert now.utcoffset() == timedelta(hours=5, minutes=30)
