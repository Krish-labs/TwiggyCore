"""Order preview, confirmation, placement and lifecycle services (Stage 4).

All guardrails live here so REST and the future MCP server share one path.
Confirmation tokens are high-entropy secrets; only their SHA-256 digest is stored.
"""

import hashlib
import json
import uuid
from datetime import UTC, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.security import issue_token, token_hash
from backend.app.models import (
    CANCELLABLE_ORDER_STATUSES,
    HIGH_VALUE_THRESHOLD_PAISE,
    LIFECYCLE_ORDER,
    Cart,
    CartItem,
    Dish,
    Order,
    OrderConfirmation,
    OrderItem,
    Restaurant,
)
from backend.app.services import carts
from backend.app.services.errors import CommerceError
from backend.app.services.eta import haversine_km, ist_now, travel_minutes
from backend.app.services.profiles import (
    DeliveryDestination,
    OrderableProfile,
    delivery_destination_from_profile,
    load_orderable_profile,
)
from backend.app.services.text_safety import sanitize_display_text

CONFIRMATION_TTL_MINUTES = 15
CONFIRMATION_TTL = timedelta(minutes=CONFIRMATION_TTL_MINUTES)


def _as_utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _to_decimal(value) -> Decimal:
    decimal_value = value if isinstance(value, Decimal) else Decimal(str(value))
    return decimal_value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def to_microdeg(value) -> int:
    return int(_to_decimal(value) * 1_000_000)


def _destination_payload(destination: DeliveryDestination) -> dict:
    return {
        "city": destination.city,
        "address": destination.address,
        "latitude_microdeg": to_microdeg(destination.latitude),
        "longitude_microdeg": to_microdeg(destination.longitude),
    }


def _destination_from_confirmation(confirmation: OrderConfirmation) -> DeliveryDestination:
    return DeliveryDestination(
        city=confirmation.delivery_city,
        address=confirmation.delivery_address,
        latitude=_to_decimal(confirmation.delivery_latitude),
        longitude=_to_decimal(confirmation.delivery_longitude),
    )


def _destination_from_order(order: Order) -> DeliveryDestination:
    return DeliveryDestination(
        city=order.delivery_city,
        address=order.delivery_address,
        latitude=_to_decimal(order.delivery_latitude),
        longitude=_to_decimal(order.delivery_longitude),
    )


def _changed_destination_fields(
    live: DeliveryDestination, stored: DeliveryDestination
) -> list[str]:
    changed = []
    if live.city != stored.city:
        changed.append("city")
    if live.address != stored.address:
        changed.append("address")
    if to_microdeg(live.latitude) != to_microdeg(stored.latitude):
        changed.append("latitude")
    if to_microdeg(live.longitude) != to_microdeg(stored.longitude):
        changed.append("longitude")
    return changed


def build_canonical_payload(
    *,
    cart_id,
    user_id,
    restaurant_id: str,
    destination: DeliveryDestination,
    items: list[dict],
    item_count: int,
    subtotal_paise: int,
    total_paise: int,
) -> dict:
    canonical_items = [
        {
            "dish_id": str(item["dish_id"]),
            "quantity": int(item["quantity"]),
            "unit_price_paise": int(item["unit_price_paise"]),
        }
        for item in sorted(items, key=lambda item: str(item["dish_id"]))
    ]
    return {
        "v": 1,
        "cart_id": str(cart_id),
        "user_id": str(user_id),
        "restaurant_id": str(restaurant_id),
        "delivery": _destination_payload(destination),
        "items": canonical_items,
        "item_count": int(item_count),
        "subtotal_paise": int(subtotal_paise),
        "total_paise": int(total_paise),
    }


def canonical_json(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def _destination_view(destination: DeliveryDestination) -> dict:
    return {
        "city": destination.city,
        "address": destination.address,
        "latitude": float(_to_decimal(destination.latitude)),
        "longitude": float(_to_decimal(destination.longitude)),
    }


def _validate_per_request_budget(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommerceError(
            422,
            "INVALID_BUDGET",
            "per_request_budget_paise must be an integer of at least 1",
            {"min_budget_paise": 1},
        )
    return value


def _effective_preview_budget(profile_budget: int, per_request_budget: int | None) -> int:
    if per_request_budget is None:
        return int(profile_budget)
    return min(int(profile_budget), int(per_request_budget))


def placement_budget(confirmation_effective_budget: int, current_profile_budget: int) -> int:
    return min(int(confirmation_effective_budget), int(current_profile_budget))


def _budget_exceeded(details: dict) -> CommerceError:
    return CommerceError(
        409,
        "BUDGET_EXCEEDED",
        "Order total exceeds the effective budget",
        details,
    )


def _cart_items_for_cart(session: Session, cart: Cart):
    return (
        session.query(CartItem, Dish)
        .join(Dish, CartItem.dish_id == Dish.id)
        .filter(CartItem.cart_id == cart.id)
        .order_by(CartItem.dish_id)
        .all()
    )


def _validate_cart_contents(
    session: Session, profile: OrderableProfile, cart: Cart, now
) -> tuple[list[tuple[CartItem, Dish]], Restaurant]:
    rows = _cart_items_for_cart(session, cart)
    if not rows:
        raise CommerceError(409, "CART_EMPTY", "Cart is empty")
    first_restaurant = None
    for item, dish in rows:
        if dish.restaurant_id != cart.restaurant_id:
            raise CommerceError(
                409,
                "CART_RESTAURANT_MISMATCH",
                "Cart item does not belong to the cart restaurant",
                {
                    "cart_restaurant_id": cart.restaurant_id,
                    "requested_restaurant_id": dish.restaurant_id,
                    "dish_id": dish.id,
                },
            )
        validated_dish, restaurant = carts.validate_orderable_dish(session, profile, dish.id, now)
        if first_restaurant is None:
            first_restaurant = restaurant
        if validated_dish.id != dish.id:
            raise CommerceError(500, "CART_INCONSISTENT", "Cart item validation mismatch")
    return rows, first_restaurant


def preview_order(
    session: Session,
    user_id,
    *,
    per_request_budget_paise: int | None = None,
    now=None,
) -> dict:
    current = now or ist_now()
    _validate_per_request_budget(per_request_budget_paise)
    profile = load_orderable_profile(session, user_id)
    destination = delivery_destination_from_profile(profile)
    try:
        cart = carts.lock_existing_cart(session, user_id)
        if cart is None:
            raise CommerceError(409, "CART_EMPTY", "Cart is empty")
        rows, _restaurant = _validate_cart_contents(session, profile, cart, current)
        view = carts.build_cart_view(session, cart, profile, current)
        live_items = [
            {
                "dish_id": dish.id,
                "quantity": int(item.quantity),
                "unit_price_paise": int(dish.price_paise),
            }
            for item, dish in rows
        ]
        subtotal = int(view["subtotal_paise"])
        total = int(view["total_paise"])
        item_count = int(view["item_count"])
        effective_budget = _effective_preview_budget(
            profile.default_budget_paise, per_request_budget_paise
        )
        if total > effective_budget:
            raise _budget_exceeded(
                {
                    "budget_paise": effective_budget,
                    "profile_budget_paise": int(profile.default_budget_paise),
                    "per_request_budget_paise": per_request_budget_paise,
                    "attempted_total_paise": total,
                }
            )
        payload = build_canonical_payload(
            cart_id=cart.id,
            user_id=user_id,
            restaurant_id=cart.restaurant_id,
            destination=destination,
            items=live_items,
            item_count=item_count,
            subtotal_paise=subtotal,
            total_paise=total,
        )
        raw_token, digest = issue_token()
        expires_at = _as_utc(current) + CONFIRMATION_TTL
        requires_high_value = total > HIGH_VALUE_THRESHOLD_PAISE
        confirmation = OrderConfirmation(
            token_hash=digest,
            user_id=user_id,
            restaurant_id=cart.restaurant_id,
            cart_id=cart.id,
            cart_hash=payload_hash(payload),
            cart_snapshot=payload,
            item_count=item_count,
            subtotal_paise=subtotal,
            total_paise=total,
            effective_budget_paise=effective_budget,
            per_request_budget_paise=per_request_budget_paise,
            requires_high_value_confirmation=requires_high_value,
            delivery_city=destination.city,
            delivery_address=destination.address,
            delivery_latitude=destination.latitude,
            delivery_longitude=destination.longitude,
            expires_at=expires_at,
        )
        session.add(confirmation)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return {
        "confirmation_id": raw_token,
        "cart_id": str(cart.id),
        "expires_at": expires_at.isoformat(),
        "expires_in_seconds": int(CONFIRMATION_TTL.total_seconds()),
        "delivery": _destination_view(destination),
        "restaurant": view["restaurant"],
        "items": view["items"],
        "item_count": item_count,
        "subtotal_paise": subtotal,
        "total_paise": total,
        "eta_minutes": view["eta_minutes"],
        "effective_budget_paise": effective_budget,
        "profile_budget_paise": int(profile.default_budget_paise),
        "per_request_budget_paise": per_request_budget_paise,
        "requires_high_value_confirmation": requires_high_value,
        "high_value_threshold_paise": HIGH_VALUE_THRESHOLD_PAISE,
    }


def _order_view(order: Order) -> dict:
    items = [
        {
            "dish_id": item.dish_id,
            "name": item.dish_name,
            "quantity": int(item.quantity),
            "unit_price_paise": int(item.unit_price_paise),
            "line_total_paise": int(item.line_total_paise),
            "veg_type": item.veg_type,
            "jain_friendly": bool(item.jain_friendly),
        }
        for item in order.items
    ]
    return {
        "order_id": str(order.id),
        "cart_id": str(order.cart_id),
        "status": order.status,
        "restaurant": {
            "id": order.restaurant_id,
            "name": order.restaurant_name,
            "city": order.restaurant_city,
            "cuisine": order.restaurant_cuisine,
        },
        "delivery": _destination_view(_destination_from_order(order)),
        "items": items,
        "item_count": int(order.item_count),
        "subtotal_paise": int(order.subtotal_paise),
        "total_paise": int(order.total_paise),
        "eta_minutes": int(order.eta_minutes),
        "effective_budget_paise": int(order.effective_budget_paise),
        "requires_high_value_confirmation": bool(order.requires_high_value_confirmation),
        "high_value_acknowledged": bool(order.high_value_acknowledged),
        "placed_at": _as_utc(order.created_at).isoformat(),
        "status_updated_at": _as_utc(order.status_updated_at).isoformat(),
        "cancelled_at": (
            _as_utc(order.cancelled_at).isoformat() if order.cancelled_at is not None else None
        ),
    }


def _parse_order_id(order_id) -> uuid.UUID:
    try:
        return order_id if isinstance(order_id, uuid.UUID) else uuid.UUID(str(order_id))
    except (ValueError, AttributeError, TypeError):
        raise CommerceError(404, "ORDER_NOT_FOUND", "Order not found") from None


def _lock_owned_order(session: Session, user_id, order_id) -> Order:
    oid = _parse_order_id(order_id)
    order = session.scalar(
        select(Order).where(Order.id == oid, Order.user_id == user_id).with_for_update()
    )
    if order is None:
        raise CommerceError(404, "ORDER_NOT_FOUND", "Order not found", {"order_id": str(oid)})
    return order


def place_order_outcome(
    session: Session,
    user_id,
    confirmation_id,
    *,
    acknowledge_high_value: bool = False,
    now=None,
) -> tuple[dict, bool]:
    """Return (order_view, replayed). Raises CommerceError on rejection."""
    if not isinstance(acknowledge_high_value, bool):
        raise CommerceError(
            422,
            "INVALID_HIGH_VALUE_ACKNOWLEDGEMENT",
            "acknowledge_high_value must be a boolean",
        )
    if not isinstance(confirmation_id, str) or not confirmation_id.strip():
        raise CommerceError(422, "INVALID_CONFIRMATION", "confirmation_id must be non-empty")
    current = now or ist_now()
    now_utc = _as_utc(current)
    digest = token_hash(confirmation_id.strip())
    try:
        confirmation = session.scalar(
            select(OrderConfirmation)
            .where(
                OrderConfirmation.token_hash == digest,
                OrderConfirmation.user_id == user_id,
            )
            .with_for_update()
        )
        if confirmation is None:
            raise CommerceError(404, "CONFIRMATION_NOT_FOUND", "Confirmation not found")
        if confirmation.consumed_at is not None:
            order = session.scalar(select(Order).where(Order.confirmation_id == confirmation.id))
            if order is None:
                raise CommerceError(
                    500,
                    "ORDER_INCONSISTENT",
                    "Consumed confirmation has no order",
                )
            view = _order_view(order)
            session.rollback()
            return view, True
        if now_utc >= _as_utc(confirmation.expires_at):
            raise CommerceError(
                409,
                "CONFIRMATION_EXPIRED",
                "Confirmation has expired",
                {"expires_at": _as_utc(confirmation.expires_at).isoformat()},
            )
        profile = load_orderable_profile(session, user_id)
        destination = delivery_destination_from_profile(profile)
        cart = carts.lock_existing_cart(session, user_id)
        if cart is None:
            raise CommerceError(
                409,
                "CART_CHANGED",
                "Cart changed since this confirmation was created",
                {"expected_item_count": int(confirmation.item_count)},
            )
        if cart.id != confirmation.cart_id:
            raise CommerceError(
                409,
                "CART_CHANGED",
                "Cart changed since this confirmation was created",
                {
                    "reason": "cart_replaced",
                    "expected_cart_id": str(confirmation.cart_id),
                    "current_cart_id": str(cart.id),
                },
            )
        if cart.restaurant_id != confirmation.restaurant_id:
            raise CommerceError(
                409,
                "CART_CHANGED",
                "Cart changed since this confirmation was created",
                {"reason": "restaurant_changed"},
            )
        stored_destination = _destination_from_confirmation(confirmation)
        changed_fields = _changed_destination_fields(destination, stored_destination)
        if changed_fields:
            raise CommerceError(
                409,
                "DELIVERY_DETAILS_CHANGED",
                "Delivery details changed since this confirmation was created",
                {"changed_fields": changed_fields},
            )
        rows, restaurant = _validate_cart_contents(session, profile, cart, current)
        live_items = [
            {
                "dish_id": dish.id,
                "quantity": int(item.quantity),
                "unit_price_paise": int(dish.price_paise),
            }
            for item, dish in rows
        ]
        live_map = {item["dish_id"]: item["quantity"] for item in live_items}
        subtotal = sum(item["unit_price_paise"] * item["quantity"] for item in live_items)
        total = subtotal
        item_count = sum(item["quantity"] for item in live_items)
        snapshot = confirmation.cart_snapshot or {}
        snapshot_items = snapshot.get("items") or []
        stored_map = {str(item["dish_id"]): int(item["quantity"]) for item in snapshot_items}
        if live_map != stored_map:
            raise CommerceError(
                409,
                "CART_CHANGED",
                "Cart changed since this confirmation was created",
                {
                    "expected_item_count": int(confirmation.item_count),
                    "current_item_count": item_count,
                },
            )
        stored_prices = {
            str(item["dish_id"]): int(item["unit_price_paise"]) for item in snapshot_items
        }
        live_prices = {item["dish_id"]: item["unit_price_paise"] for item in live_items}
        changed_dishes = sorted(
            dish_id
            for dish_id in set(stored_prices) | set(live_prices)
            if stored_prices.get(dish_id) != live_prices.get(dish_id)
        )
        if (
            changed_dishes
            or int(confirmation.total_paise) != total
            or int(confirmation.subtotal_paise) != subtotal
        ):
            raise CommerceError(
                409,
                "PRICE_CHANGED",
                "Prices changed since this confirmation was created",
                {
                    "changed_dish_ids": changed_dishes,
                    "expected_total_paise": int(confirmation.total_paise),
                    "current_total_paise": total,
                },
            )
        live_payload = build_canonical_payload(
            cart_id=cart.id,
            user_id=user_id,
            restaurant_id=cart.restaurant_id,
            destination=destination,
            items=live_items,
            item_count=item_count,
            subtotal_paise=subtotal,
            total_paise=total,
        )
        live_hash = payload_hash(live_payload)
        if live_hash != confirmation.cart_hash:
            raise CommerceError(
                409,
                "CART_CHANGED",
                "Cart changed since this confirmation was created",
            )
        placement_cap = placement_budget(
            int(confirmation.effective_budget_paise), int(profile.default_budget_paise)
        )
        if total > placement_cap:
            raise _budget_exceeded(
                {
                    "budget_paise": placement_cap,
                    "confirmation_effective_budget_paise": int(confirmation.effective_budget_paise),
                    "profile_budget_paise": int(profile.default_budget_paise),
                    "attempted_total_paise": total,
                }
            )
        requires_high_value = total > HIGH_VALUE_THRESHOLD_PAISE
        if requires_high_value and acknowledge_high_value is not True:
            raise CommerceError(
                409,
                "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED",
                "Explicit high-value acknowledgement is required for this order",
                {
                    "total_paise": total,
                    "threshold_paise": HIGH_VALUE_THRESHOLD_PAISE,
                },
            )
        distance_km = haversine_km(
            profile.latitude, profile.longitude, restaurant.lat, restaurant.lng
        )
        travel = travel_minutes(distance_km)
        max_prep = max(int(dish.prep_minutes) for _item, dish in rows)
        eta = max_prep + travel
        acknowledged = bool(requires_high_value and acknowledge_high_value is True)
        order = Order(
            user_id=user_id,
            restaurant_id=restaurant.id,
            confirmation_id=confirmation.id,
            cart_id=cart.id,
            status="PLACED",
            cart_hash=live_hash,
            restaurant_name=sanitize_display_text(restaurant.name),
            restaurant_city=restaurant.city,
            restaurant_cuisine=sanitize_display_text(restaurant.cuisine),
            delivery_city=destination.city,
            delivery_address=destination.address,
            delivery_latitude=destination.latitude,
            delivery_longitude=destination.longitude,
            item_count=item_count,
            subtotal_paise=subtotal,
            total_paise=total,
            effective_budget_paise=placement_cap,
            distance_km=Decimal(str(round(distance_km, 2))),
            travel_minutes=travel,
            eta_minutes=eta,
            requires_high_value_confirmation=requires_high_value,
            high_value_acknowledged=acknowledged,
            high_value_acknowledged_at=now_utc if acknowledged else None,
            status_updated_at=now_utc,
        )
        session.add(order)
        session.flush()
        for item, dish in rows:
            unit_price = int(dish.price_paise)
            quantity = int(item.quantity)
            session.add(
                OrderItem(
                    order_id=order.id,
                    dish_id=dish.id,
                    dish_name=sanitize_display_text(dish.name),
                    quantity=quantity,
                    unit_price_paise=unit_price,
                    line_total_paise=unit_price * quantity,
                    veg_type=dish.veg_type,
                    jain_friendly=bool(dish.jain_friendly),
                )
            )
        confirmation.consumed_at = now_utc
        confirmation.updated_at = now_utc
        session.delete(cart)
        order_id = order.id
        session.commit()
        session.expire_all()
        refreshed = session.scalar(select(Order).where(Order.id == order_id))
        view = _order_view(refreshed)
        return view, False
    except Exception:
        session.rollback()
        raise


def place_order(
    session: Session,
    user_id,
    confirmation_id,
    *,
    acknowledge_high_value: bool = False,
    now=None,
) -> dict:
    view, _replayed = place_order_outcome(
        session,
        user_id,
        confirmation_id,
        acknowledge_high_value=acknowledge_high_value,
        now=now,
    )
    return view


def list_orders(session: Session, user_id, *, limit: int = 20, offset: int = 0) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise CommerceError(422, "INVALID_PAGINATION", "limit must be between 1 and 100")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise CommerceError(422, "INVALID_PAGINATION", "offset must be non-negative")
    rows = session.scalars(
        select(Order)
        .where(Order.user_id == user_id)
        .order_by(Order.created_at.desc(), Order.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {"count": len(rows), "orders": [_order_view(order) for order in rows]}


def get_order(session: Session, user_id, order_id) -> dict:
    oid = _parse_order_id(order_id)
    order = session.scalar(select(Order).where(Order.id == oid, Order.user_id == user_id))
    if order is None:
        raise CommerceError(404, "ORDER_NOT_FOUND", "Order not found", {"order_id": str(oid)})
    return _order_view(order)


def track_order(session: Session, user_id, order_id, *, now=None) -> dict:
    current = now or ist_now()
    now_utc = _as_utc(current)
    try:
        order = _lock_owned_order(session, user_id, order_id)
        previous = order.status
        if previous in ("DELIVERED", "CANCELLED"):
            view = _order_view(order)
            session.rollback()
            return {"previous_status": previous, "advanced": False, "order": view}
        if previous not in LIFECYCLE_ORDER:
            raise CommerceError(500, "ORDER_INCONSISTENT", "Order has an unknown status")
        index = LIFECYCLE_ORDER.index(previous)
        next_status = LIFECYCLE_ORDER[index + 1]
        order_id_value = order.id
        order.status = next_status
        order.status_updated_at = now_utc
        order.updated_at = now_utc
        session.commit()
        session.expire_all()
        refreshed = session.scalar(
            select(Order).where(Order.id == order_id_value, Order.user_id == user_id)
        )
        return {
            "previous_status": previous,
            "advanced": True,
            "order": _order_view(refreshed),
        }
    except Exception:
        session.rollback()
        raise


def cancel_order(session: Session, user_id, order_id, *, now=None) -> dict:
    current = now or ist_now()
    now_utc = _as_utc(current)
    try:
        order = _lock_owned_order(session, user_id, order_id)
        if order.status == "CANCELLED":
            view = _order_view(order)
            session.rollback()
            return view
        if order.status not in CANCELLABLE_ORDER_STATUSES:
            raise CommerceError(
                409,
                "ORDER_NOT_CANCELLABLE",
                "Order cannot be cancelled in its current state",
                {
                    "order_id": str(order.id),
                    "current_status": order.status,
                    "cancellable_statuses": list(CANCELLABLE_ORDER_STATUSES),
                },
            )
        order_id_value = order.id
        order.status = "CANCELLED"
        order.cancelled_at = now_utc
        order.status_updated_at = now_utc
        order.updated_at = now_utc
        session.commit()
        session.expire_all()
        refreshed = session.scalar(
            select(Order).where(Order.id == order_id_value, Order.user_id == user_id)
        )
        return _order_view(refreshed)
    except Exception:
        session.rollback()
        raise


def purge_expired_confirmations(session: Session, *, now=None) -> int:
    """Delete only expired, never-consumed confirmations.

    Consumed confirmations are retained indefinitely for idempotency and audit.
    """
    current = _as_utc(now or ist_now())
    try:
        rows = session.scalars(
            select(OrderConfirmation).where(OrderConfirmation.consumed_at.is_(None))
        ).all()
        expired = [row for row in rows if _as_utc(row.expires_at) <= current]
        for row in expired:
            session.delete(row)
        session.commit()
        return len(expired)
    except Exception:
        session.rollback()
        raise
