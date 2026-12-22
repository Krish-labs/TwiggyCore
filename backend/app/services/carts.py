"""Cart services (Stage 3).

Every mutation derives the cart from the authenticated user id, shares one
service-layer guardrail implementation and serializes cart changes with a row
lock. Prices are always recomputed from the database in integer paise.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql, sqlite

from backend.app.models import Cart, CartItem, Dish, DishAllergen, Restaurant
from backend.app.services.errors import CommerceError
from backend.app.services.eta import haversine_km, ist_now, travel_minutes
from backend.app.services.menu import closure_reason, dish_eligibility_error
from backend.app.services.profiles import load_orderable_profile, load_profile_basics
from backend.app.services.text_safety import sanitize_display_text

_DISH_ERROR_MESSAGES = {
    "DISH_UNAVAILABLE": "Dish is unavailable",
    "DISH_QUARANTINED": "Dish is quarantined because its allergen data is not trusted",
    "UNKNOWN_ALLERGEN_DATA": "Dish has unknown allergen data",
    "DIET_CONFLICT": "Dish conflicts with the profile diet",
    "ALLERGEN_CONFLICT": "Dish contains a profile allergen",
}
_CART_CREATE_MAX_ATTEMPTS = 5


def _empty_cart_view(profile):
    return {
        "cart_id": None,
        "restaurant": None,
        "items": [],
        "item_count": 0,
        "subtotal_paise": 0,
        "total_paise": 0,
        "eta_minutes": None,
        "budget_paise": profile.default_budget_paise,
    }


def _load_cart(session, user_id, *, lock=False):
    stmt = select(Cart).where(Cart.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    return session.scalar(stmt)


def _cart_view_data(session, cart, profile, now):
    restaurant = session.get(Restaurant, cart.restaurant_id)
    if restaurant is None:
        raise CommerceError(
            500, "CART_INCONSISTENT", "Cart references a restaurant that does not exist"
        )
    distance_km = haversine_km(profile.latitude, profile.longitude, restaurant.lat, restaurant.lng)
    travel = travel_minutes(distance_km)
    reason = closure_reason(restaurant, now)
    if not restaurant.source_available:
        closure_display = "unavailable"
    else:
        closure_display = reason
    accepting = bool(restaurant.source_available) and reason is None

    rows = (
        session.query(CartItem, Dish)
        .join(Dish, CartItem.dish_id == Dish.id)
        .filter(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id)
        .all()
    )
    dish_ids = [dish.id for _item, dish in rows]
    allergens_by_dish = {}
    if dish_ids:
        allergen_rows = (
            session.query(DishAllergen)
            .filter(DishAllergen.dish_id.in_(dish_ids))
            .order_by(DishAllergen.allergen)
            .all()
        )
        for row in allergen_rows:
            allergens_by_dish.setdefault(row.dish_id, []).append(row.allergen)

    items = []
    subtotal = 0
    item_count = 0
    max_prep = None
    for item, dish in rows:
        unit_price = int(dish.price_paise)
        quantity = int(item.quantity)
        line_total = unit_price * quantity
        prep_minutes = int(dish.prep_minutes)
        subtotal += line_total
        item_count += quantity
        max_prep = prep_minutes if max_prep is None else max(max_prep, prep_minutes)
        items.append(
            {
                "dish_id": dish.id,
                "name": sanitize_display_text(dish.name),
                "quantity": quantity,
                "unit_price_paise": unit_price,
                "line_total_paise": line_total,
                "veg_type": dish.veg_type,
                "jain_friendly": bool(dish.jain_friendly),
                "allergens": sorted(allergens_by_dish.get(dish.id, [])),
                "prep_minutes": prep_minutes,
                "eta_minutes": prep_minutes + travel,
            }
        )

    eta = None if max_prep is None else max_prep + travel
    return {
        "cart_id": str(cart.id),
        "restaurant": {
            "id": restaurant.id,
            "name": sanitize_display_text(restaurant.name),
            "city": restaurant.city,
            "cuisine": sanitize_display_text(restaurant.cuisine),
            "is_accepting_orders": accepting,
            "closure_reason": closure_display,
            "distance_km": round(distance_km, 2),
            "travel_minutes": travel,
        },
        "items": items,
        "item_count": item_count,
        "subtotal_paise": subtotal,
        "total_paise": subtotal,
        "eta_minutes": eta,
        "budget_paise": profile.default_budget_paise,
    }


def view_cart(session, user_id, *, now=None):
    """Return the current user's cart; allowed even with unresolved allergens."""
    profile = load_profile_basics(session, user_id)
    current = now or ist_now()
    cart = _load_cart(session, user_id)
    if cart is None:
        return _empty_cart_view(profile)
    return _cart_view_data(session, cart, profile, current)


def _cart_subtotal(session, cart):
    rows = (
        session.query(CartItem.quantity, Dish.price_paise)
        .join(Dish, CartItem.dish_id == Dish.id)
        .filter(CartItem.cart_id == cart.id)
        .all()
    )
    return sum(int(quantity) * int(price_paise) for quantity, price_paise in rows)


def _validate_quantity(quantity):
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        raise CommerceError(
            422,
            "INVALID_QUANTITY",
            "Quantity must be an integer of at least 1",
            {"min_quantity": 1, "max_quantity": 99},
        )
    if quantity > 99:
        raise CommerceError(
            409,
            "QUANTITY_LIMIT_EXCEEDED",
            "Quantity limit exceeded",
            {"max_quantity": 99, "requested_quantity": quantity},
        )


def _validate_orderable_dish(session, profile, dish_id, now):
    dish = session.get(Dish, dish_id)
    if dish is None:
        raise CommerceError(404, "DISH_NOT_FOUND", "Dish not found", {"dish_id": dish_id})
    restaurant = session.get(Restaurant, dish.restaurant_id)
    if restaurant is None or not restaurant.source_available:
        raise CommerceError(
            409,
            "RESTAURANT_UNAVAILABLE",
            "Restaurant is unavailable",
            {"restaurant_id": dish.restaurant_id},
        )
    reason = closure_reason(restaurant, now)
    if reason is not None:
        raise CommerceError(
            409,
            "RESTAURANT_CLOSED",
            "Restaurant is not accepting orders",
            {"restaurant_id": restaurant.id, "closure_reason": reason},
        )
    allergen_values = [
        row.allergen
        for row in session.query(DishAllergen).filter(DishAllergen.dish_id == dish.id).all()
    ]
    code = dish_eligibility_error(dish, allergen_values, profile.diet, profile.allergens)
    if code is not None:
        details = {"dish_id": dish.id}
        if code == "ALLERGEN_CONFLICT":
            details["conflicting_allergens"] = sorted(set(allergen_values) & set(profile.allergens))
        raise CommerceError(409, code, _DISH_ERROR_MESSAGES[code], details)
    return dish, restaurant


def _enforce_budget(profile, current_total, attempted_total):
    if attempted_total > profile.default_budget_paise:
        raise CommerceError(
            409,
            "BUDGET_EXCEEDED",
            "Cart total exceeds the profile default budget",
            {
                "budget_paise": profile.default_budget_paise,
                "attempted_total_paise": attempted_total,
                "current_total_paise": current_total,
            },
        )


def _insert_cart_if_missing(session, user_id, restaurant_id):
    values = {"id": uuid.uuid4(), "user_id": user_id, "restaurant_id": restaurant_id}
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        stmt = (
            postgresql.insert(Cart)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
    elif dialect == "sqlite":
        stmt = (
            sqlite.insert(Cart).values(**values).on_conflict_do_nothing(index_elements=["user_id"])
        )
    else:
        raise RuntimeError(f"unsupported database dialect: {dialect}")
    session.execute(stmt)


def _dish_restaurant_id(session, dish_id):
    """Read only the restaurant id so the Dish entity is not cached before the lock."""
    return session.scalar(select(Dish.restaurant_id).where(Dish.id == dish_id))


def _lock_or_create_cart(session, user_id, restaurant_id):
    """Upsert and lock the user's cart, retrying a concurrent last-item delete.

    ``ON CONFLICT DO NOTHING`` is a no-op when the cart already exists. If a
    concurrent DELETE removes the last item and deletes the cart row before our
    ``SELECT ... FOR UPDATE`` runs, that select returns no row. Each retry
    re-inserts the cart in the same transaction and locks it; the number of
    attempts is bounded so sustained delete contention fails closed instead of
    looping forever. Relies on PostgreSQL READ COMMITTED per-statement snapshots.
    """
    for _attempt in range(_CART_CREATE_MAX_ATTEMPTS):
        _insert_cart_if_missing(session, user_id, restaurant_id)
        cart = _load_cart(session, user_id, lock=True)
        if cart is not None:
            return cart
    return None


def add_cart_item(session, user_id, dish_id, quantity=1, *, now=None):
    """Add a dish to the cart; restaurant/dish validation runs under the cart lock."""
    current = now or ist_now()
    _validate_quantity(quantity)
    profile = load_orderable_profile(session, user_id)
    try:
        restaurant_id = _dish_restaurant_id(session, dish_id)
        if restaurant_id is None:
            raise CommerceError(404, "DISH_NOT_FOUND", "Dish not found", {"dish_id": dish_id})
        cart = _lock_or_create_cart(session, user_id, restaurant_id)
        if cart is None:
            raise CommerceError(
                500,
                "CART_INCONSISTENT",
                "Cart could not be created under concurrent modification",
            )
        dish, _restaurant = _validate_orderable_dish(session, profile, dish_id, current)
        if cart.restaurant_id != dish.restaurant_id:
            raise CommerceError(
                409,
                "CART_RESTAURANT_MISMATCH",
                "Cart already contains items from another restaurant",
                {
                    "cart_restaurant_id": cart.restaurant_id,
                    "requested_restaurant_id": dish.restaurant_id,
                },
            )
        item = session.get(CartItem, (cart.id, dish.id))
        current_total = _cart_subtotal(session, cart)
        if item is None:
            new_quantity = quantity
            attempted_total = current_total + new_quantity * int(dish.price_paise)
            _enforce_budget(profile, current_total, attempted_total)
            session.add(CartItem(cart_id=cart.id, dish_id=dish.id, quantity=new_quantity))
        else:
            new_quantity = int(item.quantity) + quantity
            if new_quantity > 99:
                raise CommerceError(
                    409,
                    "QUANTITY_LIMIT_EXCEEDED",
                    "Quantity limit exceeded",
                    {
                        "dish_id": dish.id,
                        "current_quantity": int(item.quantity),
                        "requested_increment": quantity,
                        "max_quantity": 99,
                    },
                )
            attempted_total = current_total + quantity * int(dish.price_paise)
            _enforce_budget(profile, current_total, attempted_total)
            item.quantity = new_quantity
        cart.updated_at = datetime.now(UTC)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return view_cart(session, user_id, now=current)


def update_cart_item(session, user_id, dish_id, quantity, *, now=None):
    current = now or ist_now()
    _validate_quantity(quantity)
    profile = load_orderable_profile(session, user_id)
    try:
        cart = _load_cart(session, user_id, lock=True)
        if cart is None:
            raise CommerceError(
                404, "CART_ITEM_NOT_FOUND", "Cart item not found", {"dish_id": dish_id}
            )
        item = session.get(CartItem, (cart.id, dish_id))
        if item is None:
            raise CommerceError(
                404, "CART_ITEM_NOT_FOUND", "Cart item not found", {"dish_id": dish_id}
            )
        dish, _restaurant = _validate_orderable_dish(session, profile, dish_id, current)
        if dish.restaurant_id != cart.restaurant_id:
            raise CommerceError(
                409,
                "CART_RESTAURANT_MISMATCH",
                "Cart item does not belong to the cart restaurant",
                {
                    "cart_restaurant_id": cart.restaurant_id,
                    "requested_restaurant_id": dish.restaurant_id,
                },
            )
        current_total = _cart_subtotal(session, cart)
        attempted_total = (
            current_total
            - int(item.quantity) * int(dish.price_paise)
            + quantity * int(dish.price_paise)
        )
        _enforce_budget(profile, current_total, attempted_total)
        item.quantity = quantity
        cart.updated_at = datetime.now(UTC)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return view_cart(session, user_id, now=current)


def delete_cart_item(session, user_id, dish_id, *, now=None):
    """Remove an item; allowed with unresolved allergens and for cleanup when closed."""
    current = now or ist_now()
    load_profile_basics(session, user_id)
    try:
        cart = _load_cart(session, user_id, lock=True)
        if cart is None:
            raise CommerceError(
                404, "CART_ITEM_NOT_FOUND", "Cart item not found", {"dish_id": dish_id}
            )
        item = session.get(CartItem, (cart.id, dish_id))
        if item is None:
            raise CommerceError(
                404, "CART_ITEM_NOT_FOUND", "Cart item not found", {"dish_id": dish_id}
            )
        session.delete(item)
        session.flush()
        remaining = session.scalar(
            select(func.count()).select_from(CartItem).where(CartItem.cart_id == cart.id)
        )
        if remaining == 0:
            session.delete(cart)
        else:
            cart.updated_at = datetime.now(UTC)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return view_cart(session, user_id, now=current)


def lock_existing_cart(session, user_id):
    """Public wrapper used by Stage 4 order services to lock an existing cart."""
    return _load_cart(session, user_id, lock=True)


def validate_orderable_dish(session, profile, dish_id, now):
    """Public wrapper over the Stage 3 orderability guardrail."""
    return _validate_orderable_dish(session, profile, dish_id, now)


def build_cart_view(session, cart, profile, now):
    """Public wrapper over the Stage 3 cart view normalization."""
    return _cart_view_data(session, cart, profile, now)
