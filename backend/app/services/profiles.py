import unicodedata
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from backend.app.models import UserProfile, UserProfileAllergenInput, UserProfileAllergenMatch
from backend.app.services.errors import CommerceError

ALIASES = {"milk": ("dairy",), "eggs": ("egg",), "nuts": ("peanut", "tree_nut")}
CANONICAL = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
CITIES = ("Pune", "Mumbai", "Bengaluru", "Delhi", "Hyderabad", "Chennai")
CITY_ALIASES = {"bangalore": "bengaluru"}
CITY_COORDINATES = {
    "Pune": (18.511590, 73.874473),
    "Mumbai": (19.058968, 72.878222),
    "Bengaluru": (12.968014, 77.587095),
    "Delhi": (28.622484, 77.214566),
    "Hyderabad": (17.389228, 78.480360),
    "Chennai": (13.068930, 80.274672),
}
DIETS = {"veg", "jain", "eggetarian", "nonveg"}


def normalize_city(value: str) -> str:
    key = " ".join(value.split()).casefold()
    key = CITY_ALIASES.get(key, key)
    for city in CITIES:
        if key == city.casefold():
            return city
    raise ValueError(f"Unsupported city. Supported cities: {', '.join(CITIES)}")


def normalize_allergen(value: str) -> tuple[str, tuple[str, ...], str]:
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    normalized = "_".join(normalized.replace("-", "_").split())
    matches = ALIASES.get(normalized, (normalized,) if normalized in CANONICAL else ())
    return normalized, matches, "resolved" if matches else "unresolved"


def validate_allergens(values):
    if not isinstance(values, list):
        raise ValueError("allergens must be a list")
    result = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("allergen entries must be non-empty strings")
        result.append((value, *normalize_allergen(value)))
    return result


def persist_allergens(session: Session, user_id, values):
    for ordinal, (raw, normalized, matches, status) in enumerate(validate_allergens(values)):
        row = UserProfileAllergenInput(
            user_id=user_id,
            raw_value=raw,
            normalized_value=normalized,
            resolution_status=status,
            input_ordinal=ordinal,
        )
        session.add(row)
        session.flush()
        for canonical in matches:
            session.add(UserProfileAllergenMatch(input_id=row.id, canonical_allergen=canonical))


def validate_allergen_records(session: Session, user_id):
    inputs = (
        session.query(UserProfileAllergenInput)
        .filter_by(user_id=user_id)
        .order_by(UserProfileAllergenInput.input_ordinal)
        .all()
    )
    for row in inputs:
        actual = {m.canonical_allergen for m in row.matches}
        if row.resolution_status == "unresolved" and actual:
            raise ValueError("inconsistent allergen profile")
        if row.resolution_status == "resolved" and not actual:
            raise ValueError("inconsistent allergen profile")
        if row.resolution_status not in ("resolved", "unresolved") or not actual <= CANONICAL:
            raise ValueError("inconsistent allergen profile")
    return inputs


def require_resolved_allergens(session: Session, user_id):
    for row in validate_allergen_records(session, user_id):
        if row.resolution_status == "unresolved":
            raise ValueError("unresolved profile allergen must be resolved")


@dataclass(frozen=True)
class ProfileBasics:
    user_id: object
    city: str
    diet: str
    default_budget_paise: int
    latitude: float
    longitude: float
    address: str | None
    latitude_decimal: Decimal
    longitude_decimal: Decimal


@dataclass(frozen=True)
class OrderableProfile(ProfileBasics):
    allergens: frozenset[str]


@dataclass(frozen=True)
class DeliveryDestination:
    city: str
    address: str | None
    latitude: Decimal
    longitude: Decimal


def delivery_destination_from_profile(profile: ProfileBasics) -> DeliveryDestination:
    """Build the destination snapshot from the same profile values already loaded."""
    return DeliveryDestination(
        city=profile.city,
        address=profile.address,
        latitude=profile.latitude_decimal,
        longitude=profile.longitude_decimal,
    )


def _profile_inconsistent() -> CommerceError:
    return CommerceError(500, "PROFILE_INCONSISTENT", "Profile data is missing or inconsistent")


def load_profile_basics(session: Session, user_id) -> ProfileBasics:
    """Load validated profile fields without judging allergen resolution status.

    This is one consistent profile-row snapshot used for budget, allergens and the
    delivery destination. There is no profile-mutation endpoint today; a future
    mutation endpoint must lock the user's profile row (FOR UPDATE) to serialize
    against order preview/placement snapshots.
    """
    profile = session.get(UserProfile, user_id)
    if profile is None:
        raise _profile_inconsistent()
    if (
        profile.diet not in DIETS
        or profile.default_budget_paise is None
        or profile.default_budget_paise <= 0
        or profile.latitude is None
        or profile.longitude is None
        or not isinstance(profile.city, str)
        or not profile.city.strip()
    ):
        raise _profile_inconsistent()
    if profile.address is not None and not isinstance(profile.address, str):
        raise _profile_inconsistent()
    try:
        latitude_decimal = Decimal(str(profile.latitude)).quantize(Decimal("0.000001"))
        longitude_decimal = Decimal(str(profile.longitude)).quantize(Decimal("0.000001"))
        latitude = float(latitude_decimal)
        longitude = float(longitude_decimal)
    except (TypeError, ValueError, ArithmeticError):
        raise _profile_inconsistent() from None
    return ProfileBasics(
        user_id=user_id,
        city=profile.city,
        diet=profile.diet,
        default_budget_paise=int(profile.default_budget_paise),
        latitude=latitude,
        longitude=longitude,
        address=profile.address,
        latitude_decimal=latitude_decimal,
        longitude_decimal=longitude_decimal,
    )


def load_orderable_profile(session: Session, user_id) -> OrderableProfile:
    """Load the profile for search, menu and cart mutations.

    Fails closed: inconsistent allergen rows raise ``PROFILE_INCONSISTENT`` (500)
    and unresolved allergens raise ``PROFILE_ALLERGEN_UNRESOLVED`` (409).
    """
    basics = load_profile_basics(session, user_id)
    try:
        records = validate_allergen_records(session, user_id)
    except ValueError:
        raise _profile_inconsistent() from None
    unresolved = [row for row in records if row.resolution_status == "unresolved"]
    if unresolved:
        raise CommerceError(
            409,
            "PROFILE_ALLERGEN_UNRESOLVED",
            "Resolve all profile allergens before ordering",
            {"unresolved_count": len(unresolved)},
        )
    allergens = frozenset(match.canonical_allergen for row in records for match in row.matches)
    if not allergens <= CANONICAL:
        raise _profile_inconsistent()
    return OrderableProfile(
        user_id=basics.user_id,
        city=basics.city,
        diet=basics.diet,
        default_budget_paise=basics.default_budget_paise,
        latitude=basics.latitude,
        longitude=basics.longitude,
        address=basics.address,
        latitude_decimal=basics.latitude_decimal,
        longitude_decimal=basics.longitude_decimal,
        allergens=allergens,
    )
