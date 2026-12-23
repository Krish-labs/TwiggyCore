"""Durable, owner-scoped approval and MCP-only order placement service."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.models import GeniePendingOrder, GenieToolExecution
from backend.app.services.genie_crypto import GenieCryptoError, get_token_cipher
from backend.app.services.genie_mcp_client import MCPClientError, McpToolGateway
from backend.app.services.genie_turns import begin_tool_execution, finish_tool_execution

HIGH_VALUE_THRESHOLD_PAISE = 200_000
ACTIVE_PREVIEW_STATES = ("PENDING_APPROVAL", "AWAITING_HIGH_VALUE_ACK", "READY_TO_PLACE")


class PendingOrderNotFound(RuntimeError):
    """Pending order is absent or belongs to another user."""


class PendingOrderConflict(RuntimeError):
    """Pending order cannot perform the requested transition."""


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _canonical_hash(payload: Any) -> str:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _unwrap(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, dict):
        return data
    result = payload.get("result")
    return result if isinstance(result, dict) else payload


def _confirmation_aad(row_id: uuid.UUID, user_id: uuid.UUID, conversation_id: uuid.UUID) -> bytes:
    return f"genie-pending-order:{row_id}:{user_id}:{conversation_id}".encode("ascii")


def capture_preview(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    turn_id: uuid.UUID,
    structured_content: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Encrypt and persist the raw confirmation before returning safe model data."""
    data = _unwrap(structured_content)
    confirmation_id = data.get("confirmation_id")
    if not isinstance(confirmation_id, str) or not confirmation_id:
        raise PendingOrderConflict("preview result did not contain a confirmation")
    restaurant = data.get("restaurant")
    delivery = data.get("delivery")
    items = data.get("items")
    cart_id = data.get("cart_id")
    total = data.get("total_paise")
    expires_at_raw = data.get("expires_at")
    if (
        not isinstance(restaurant, dict)
        or not isinstance(restaurant.get("id"), str)
        or not isinstance(delivery, dict)
        or not isinstance(items, list)
        or not isinstance(cart_id, str)
        or not isinstance(total, int)
        or isinstance(total, bool)
        or not isinstance(expires_at_raw, str)
    ):
        raise PendingOrderConflict("preview result was invalid")
    try:
        expires_at = _utc(datetime.fromisoformat(expires_at_raw))
    except ValueError:
        raise PendingOrderConflict("preview result was invalid") from None
    current = _utc(now or datetime.now(UTC))
    if expires_at <= current:
        raise PendingOrderConflict("preview expired before it could be saved")

    safe_items = []
    for item in items:
        if not isinstance(item, dict):
            raise PendingOrderConflict("preview result was invalid")
        safe_items.append(
            {
                "dish_id": str(item.get("dish_id", "")),
                "name": str(item.get("name", ""))[:200],
                "quantity": item.get("quantity"),
                "unit_price_paise": item.get("unit_price_paise"),
                "line_total_paise": item.get("line_total_paise"),
            }
        )
    summary = {
        "restaurant": {
            "id": restaurant["id"],
            "name": str(restaurant.get("name", ""))[:200],
        },
        "items": safe_items,
        "item_count": data.get("item_count"),
        "subtotal_paise": data.get("subtotal_paise"),
        "total_paise": total,
        "currency": "INR",
        "eta_minutes": data.get("eta_minutes"),
        "requires_high_value_confirmation": total > HIGH_VALUE_THRESHOLD_PAISE,
        "expires_at": expires_at.isoformat(),
    }
    binding = {
        "cart_id": cart_id,
        "restaurant_id": restaurant["id"],
        "items": safe_items,
        "total_paise": total,
        "delivery": {
            key: delivery.get(key) for key in ("city", "address", "latitude", "longitude")
        },
    }
    row_id = uuid.uuid4()
    nonce, ciphertext = get_token_cipher().encrypt(
        confirmation_id,
        aad=_confirmation_aad(row_id, user_id, conversation_id),
    )
    row = GeniePendingOrder(
        id=row_id,
        user_id=user_id,
        conversation_id=conversation_id,
        turn_id=turn_id,
        restaurant_id=restaurant["id"],
        cart_id=cart_id,
        cart_hash=_canonical_hash(binding),
        destination_fingerprint=_canonical_hash(binding["delivery"]),
        total_paise=total,
        preview_summary=summary,
        confirmation_hash=hashlib.sha256(confirmation_id.encode("utf-8")).hexdigest(),
        confirmation_nonce=nonce,
        confirmation_ciphertext=ciphertext,
        status="PENDING_APPROVAL",
        created_at=current,
        expires_at=expires_at,
    )
    try:
        db.add(row)
        # New previews supersede unconsumed previews for this user's same cart.
        old = db.scalars(
            select(GeniePendingOrder)
            .where(
                GeniePendingOrder.user_id == user_id,
                GeniePendingOrder.cart_id == cart_id,
                GeniePendingOrder.id != row_id,
                GeniePendingOrder.status.in_(ACTIVE_PREVIEW_STATES),
            )
            .with_for_update()
        ).all()
        for prior in old:
            prior.status = "REJECTED"
            prior.last_error_code = "SUPERSEDED_BY_NEW_PREVIEW"
        db.commit()
    except Exception:
        db.rollback()
        raise

    model_safe = {
        **summary,
        "pending_order_id": str(row.id),
        "approval_status": row.status,
        "preview_only": True,
        "explicit_confirmation_required": True,
        "order_placed": False,
    }
    return model_safe


def get_pending_order(db: Session, *, user_id: uuid.UUID, pending_order_id: uuid.UUID):
    row = db.scalar(
        select(GeniePendingOrder).where(
            GeniePendingOrder.id == pending_order_id,
            GeniePendingOrder.user_id == user_id,
        )
    )
    if row is None:
        raise PendingOrderNotFound
    if row.status in ACTIVE_PREVIEW_STATES and datetime.now(UTC) >= _utc(row.expires_at):
        row.status = "EXPIRED"
        db.commit()
    if (
        row.status == "PLACING"
        and row.placement_started_at is not None
        and datetime.now(UTC) - _utc(row.placement_started_at) > timedelta(minutes=10)
    ):
        row.status = "OUTCOME_UNKNOWN"
        row.last_error_code = "PLACEMENT_INTERRUPTED"
        intent = db.scalar(
            select(GenieToolExecution)
            .where(
                GenieToolExecution.turn_id == row.turn_id,
                GenieToolExecution.tool_name == "place_order",
                GenieToolExecution.status == "STARTED",
            )
            .with_for_update()
        )
        if intent is not None:
            intent.status = "OUTCOME_UNKNOWN"
            intent.error_code = "PLACEMENT_INTERRUPTED"
            intent.completed_at = datetime.now(UTC)
        db.commit()
    return row


def safe_pending_order(row: GeniePendingOrder) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "summary": row.preview_summary,
        "total_paise": int(row.total_paise),
        "currency": "INR",
        "expires_at": _utc(row.expires_at).isoformat(),
        "status": row.status,
        "approval_required": row.status == "PENDING_APPROVAL",
        "high_value_acknowledgement_required": row.status == "AWAITING_HIGH_VALUE_ACK",
        "order_id": str(row.placed_order_id) if row.placed_order_id else None,
    }


def _lock_pending(db: Session, user_id: uuid.UUID, pending_order_id: uuid.UUID):
    row = db.scalar(
        select(GeniePendingOrder)
        .where(
            GeniePendingOrder.id == pending_order_id,
            GeniePendingOrder.user_id == user_id,
        )
        .with_for_update()
    )
    if row is None:
        raise PendingOrderNotFound
    return row


def _expire_if_needed(db: Session, row: GeniePendingOrder, now: datetime) -> None:
    if row.status in ACTIVE_PREVIEW_STATES:
        if _utc(now) >= _utc(row.expires_at):
            row.status = "EXPIRED"
            db.commit()
            raise PendingOrderConflict("pending order expired")


def _decrypt_confirmation(row: GeniePendingOrder) -> str:
    return get_token_cipher().decrypt(
        row.confirmation_nonce,
        row.confirmation_ciphertext,
        aad=_confirmation_aad(row.id, row.user_id, row.conversation_id),
    )


async def _place_locked(
    db: Session,
    row: GeniePendingOrder,
    *,
    bearer_token: str,
    mcp_url: str | None = None,
    now: datetime | None = None,
    gateway_factory=None,
) -> dict[str, Any]:
    current = _utc(now or datetime.now(UTC))
    _expire_if_needed(db, row, current)
    if row.status == "PLACED":
        return safe_pending_order(row)
    if row.status != "READY_TO_PLACE":
        raise PendingOrderConflict("pending order is not ready to place")
    claimed = db.execute(
        update(GeniePendingOrder)
        .where(
            GeniePendingOrder.id == row.id,
            GeniePendingOrder.user_id == row.user_id,
            GeniePendingOrder.status == "READY_TO_PLACE",
        )
        .values(status="PLACING")
        .returning(GeniePendingOrder.id)
    ).scalar_one_or_none()
    if claimed is None:
        db.rollback()
        db.refresh(row)
        if row.status == "PLACED":
            return safe_pending_order(row)
        raise PendingOrderConflict("pending order placement is already in progress")
    row.status = "PLACING"
    row.placement_started_at = current
    db.commit()

    placement_call_key = hashlib.sha256(f"place:{row.id}".encode("ascii")).hexdigest()
    begin_tool_execution(
        db,
        turn_id=row.turn_id,
        call_key=placement_call_key,
        tool_name="place_order",
    )
    try:
        confirmation_id = _decrypt_confirmation(row)
        factory = gateway_factory or McpToolGateway
        gateway = factory(
            mcp_url=mcp_url if mcp_url is not None else settings.genie_mcp_url,
            bearer_token=bearer_token,
            timeout_seconds=settings.genie_mcp_timeout_seconds,
        )
        async with gateway:
            outcome = await gateway.call_tool(
                "place_order",
                {
                    "confirmation_id": confirmation_id,
                    "acknowledge_high_value": row.total_paise > HIGH_VALUE_THRESHOLD_PAISE,
                },
            )
    except GenieCryptoError:
        row.status = "FAILED"
        row.last_error_code = "CONFIRMATION_DECRYPTION_FAILED"
        finish_tool_execution(
            db,
            turn_id=row.turn_id,
            call_key=placement_call_key,
            status="FAILED",
            error_code=row.last_error_code,
        )
        db.commit()
        raise PendingOrderConflict("stored order approval could not be validated") from None
    except MCPClientError as exc:
        row.status = "OUTCOME_UNKNOWN" if exc.outcome_unknown else "FAILED"
        row.last_error_code = exc.code
        finish_tool_execution(
            db,
            turn_id=row.turn_id,
            call_key=placement_call_key,
            status="OUTCOME_UNKNOWN" if exc.outcome_unknown else "FAILED",
            error_code=exc.code,
        )
        db.commit()
        raise PendingOrderConflict("order placement outcome is unknown") from None
    except Exception:
        row.status = "OUTCOME_UNKNOWN"
        row.last_error_code = "MCP_UNAVAILABLE"
        finish_tool_execution(
            db,
            turn_id=row.turn_id,
            call_key=placement_call_key,
            status="OUTCOME_UNKNOWN",
            error_code="MCP_UNAVAILABLE",
        )
        db.commit()
        raise PendingOrderConflict("order placement outcome is unknown") from None
    finally:
        confirmation_id = ""

    if not outcome.ok:
        row.status = "FAILED"
        row.last_error_code = outcome.error_code or "PLACE_ORDER_REJECTED"
        finish_tool_execution(
            db,
            turn_id=row.turn_id,
            call_key=placement_call_key,
            status="FAILED",
            error_code=row.last_error_code,
        )
        db.commit()
        raise PendingOrderConflict("order placement was rejected")
    data = _unwrap(outcome.structured_content or {})
    order = data.get("order") if isinstance(data.get("order"), dict) else data
    try:
        order_id = uuid.UUID(str(order.get("order_id") or order.get("id")))
    except (ValueError, TypeError, AttributeError):
        row.status = "OUTCOME_UNKNOWN"
        row.last_error_code = "UNEXPECTED_TOOL_RESPONSE"
        finish_tool_execution(
            db,
            turn_id=row.turn_id,
            call_key=placement_call_key,
            status="OUTCOME_UNKNOWN",
            error_code=row.last_error_code,
        )
        db.commit()
        raise PendingOrderConflict("order placement outcome is unknown") from None
    row.placed_order_id = order_id
    row.status = "PLACED"
    row.last_error_code = None
    finish_tool_execution(
        db,
        turn_id=row.turn_id,
        call_key=placement_call_key,
        status="SUCCEEDED",
        safe_result={"order_id": str(order_id), "total_paise": int(row.total_paise)},
    )
    db.commit()
    return safe_pending_order(row)


async def approve_pending_order(
    db: Session,
    *,
    user_id: uuid.UUID,
    pending_order_id: uuid.UUID,
    bearer_token: str,
    mcp_url: str | None = None,
    now: datetime | None = None,
    gateway_factory=None,
) -> dict[str, Any]:
    row = _lock_pending(db, user_id, pending_order_id)
    current = _utc(now or datetime.now(UTC))
    _expire_if_needed(db, row, current)
    if row.status == "PLACED":
        return safe_pending_order(row)
    if row.status != "PENDING_APPROVAL":
        raise PendingOrderConflict("pending order cannot be approved in its current state")
    row.approved_at = current
    if row.total_paise > HIGH_VALUE_THRESHOLD_PAISE:
        row.status = "AWAITING_HIGH_VALUE_ACK"
        db.commit()
        return safe_pending_order(row)
    row.status = "READY_TO_PLACE"
    db.commit()
    return await _place_locked(
        db,
        row,
        bearer_token=bearer_token,
        mcp_url=mcp_url,
        now=current,
        gateway_factory=gateway_factory,
    )


async def acknowledge_high_value(
    db: Session,
    *,
    user_id: uuid.UUID,
    pending_order_id: uuid.UUID,
    bearer_token: str,
    mcp_url: str | None = None,
    now: datetime | None = None,
    gateway_factory=None,
) -> dict[str, Any]:
    row = _lock_pending(db, user_id, pending_order_id)
    current = _utc(now or datetime.now(UTC))
    _expire_if_needed(db, row, current)
    if row.status != "AWAITING_HIGH_VALUE_ACK" or row.approved_at is None:
        raise PendingOrderConflict("high-value acknowledgement requires prior approval")
    if row.total_paise <= HIGH_VALUE_THRESHOLD_PAISE:
        raise PendingOrderConflict("high-value acknowledgement is not applicable")
    row.high_value_acknowledged_at = current
    row.status = "READY_TO_PLACE"
    db.commit()
    return await _place_locked(
        db,
        row,
        bearer_token=bearer_token,
        mcp_url=mcp_url,
        now=current,
        gateway_factory=gateway_factory,
    )


def reject_pending_order(
    db: Session, *, user_id: uuid.UUID, pending_order_id: uuid.UUID, now=None
) -> dict[str, Any]:
    row = _lock_pending(db, user_id, pending_order_id)
    current = _utc(now or datetime.now(UTC))
    _expire_if_needed(db, row, current)
    if row.status not in ACTIVE_PREVIEW_STATES:
        raise PendingOrderConflict("pending order cannot be rejected in its current state")
    row.status = "REJECTED"
    db.commit()
    return safe_pending_order(row)


__all__ = [
    "PendingOrderConflict",
    "PendingOrderNotFound",
    "acknowledge_high_value",
    "approve_pending_order",
    "capture_preview",
    "get_pending_order",
    "reject_pending_order",
    "safe_pending_order",
]
