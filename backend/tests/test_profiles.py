import pytest

from backend.app.services.profiles import normalize_allergen, normalize_city, validate_allergens


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("milk", ("dairy",)),
        (" eggs ", ("egg",)),
        ("NUTS", ("peanut", "tree_nut")),
        ("tree_nut", ("tree_nut",)),
        ("unknown-food", ()),
    ],
)
def test_allergen_normalization(raw, expected):
    _, matches, status = normalize_allergen(raw)
    assert matches == expected
    assert status == ("resolved" if expected else "unresolved")


@pytest.mark.parametrize("value", [None, 2, "", "   "])
def test_malformed_allergen_rejected(value):
    with pytest.raises(ValueError):
        validate_allergens([value])


def test_allergens_must_be_list():
    with pytest.raises(ValueError):
        validate_allergens("milk")


def test_city_normalization():
    assert normalize_city("  bAnGaLoRe ") == "Bengaluru"
    assert normalize_city("PUNE") == "Pune"
    with pytest.raises(ValueError):
        normalize_city("Kolkata")
