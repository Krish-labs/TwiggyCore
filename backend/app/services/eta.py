"""Deterministic delivery ETA helpers (Stage 3).

Formula (approved in docs/DECISIONS.md):
- Haversine distance between the profile coordinates and the restaurant
  coordinates with an Earth radius of 6371.0 km.
- Fixed travel speed of 20 km/h (3 minutes per km).
- ``travel_minutes = ceil(distance_km * 3)`` using the unrounded distance.
- ``eta_minutes = prep_minutes + travel_minutes``.

Profile coordinates are deterministic per-city-centre estimates, not the user's
exact address.
"""

import math
from datetime import datetime
from zoneinfo import ZoneInfo

EARTH_RADIUS_KM = 6371.0
TRAVEL_SPEED_KMH = 20.0
MINUTES_PER_KM = 60.0 / TRAVEL_SPEED_KMH
IST = ZoneInfo("Asia/Kolkata")


def ist_now() -> datetime:
    """Current time in India Standard Time (open-hours clock)."""
    return datetime.now(IST)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometres between two WGS84 points."""
    phi1 = math.radians(float(lat1))
    phi2 = math.radians(float(lat2))
    delta_phi = math.radians(float(lat2) - float(lat1))
    delta_lambda = math.radians(float(lng2) - float(lng1))
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def travel_minutes(distance_km: float) -> int:
    """Travel time using the fixed 20 km/h model and ceiling rounding."""
    distance = float(distance_km)
    if distance < 0:
        raise ValueError("distance_km must be non-negative")
    return math.ceil(distance * MINUTES_PER_KM)


def delivery_eta_minutes(prep_minutes: int, distance_km: float) -> int:
    """Dish or order ETA: preparation time plus ceiling-rounded travel time."""
    return int(prep_minutes) + travel_minutes(distance_km)
