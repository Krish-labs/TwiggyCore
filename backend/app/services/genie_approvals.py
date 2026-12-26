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
from backend.app.models import GenieApprovalAudit, GeniePendingOrder, GenieToolExecution, User
from backend.app.services.genie_crypto import GenieCryptoError, get_token_cipher
from backend.app.services.genie_mcp_client import MCPClientError, McpToolGateway
from backend.app.services.genie_turns import begin_tool_execution, finish_tool_execution

HIGH_VALUE_THRESHOLD_PAISE = 200_000
ACTIVE_PREVIEW_STATES = ("PENDING_APPROVAL", "AWAITING_HIGH_VALUE_ACK", "READY_TO_PLACE")
APPROVAL_AUDIT_OUTCOMES = frozenset(
    {
        "ACCEPTED",  # Retained for rows created by older application versions.
        "PROCESSING",
        "PLACED",
        "ACKNOWLEDGEMENT_REQUIRED",
        "EXPIRED",
        "DUPLICATE",
        "REJECTED",
        "ACTION_FAILED",
        "PLACEMENT_FAILED",
        "OUTCOME_UNKNOWN",
    }
)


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
        owner = db.scalar(select(User).where(User.id == user_id).with_for_update())
        if owner is None:
            raise PendingOrderConflict("preview owner no longer exists")
        db.add(row)
        # The owner row serializes first previews too, when no existing preview row can be locked.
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
    if row.status == "PLACING" and _is_stale_placement(row):
        _resolve_stale_placement(db, row)
        db.refresh(row)
    return row


def _is_stale_placement(row: GeniePendingOrder) -> bool:
    return row.placement_started_at is not None and datetime.now(UTC) - _utc(
        row.placement_started_at
    ) > timedelta(minutes=10)


def _resolve_stale_placement(db: Session, row: GeniePendingOrder) -> bool:
    """Recover a placement that never reached a terminal state.

    The conditional update rechecks ``status = 'PLACING'`` so a placement that
    already reached ``PLACED`` (or any other terminal state) is never
    overwritten. Only a still-``PLACING`` row is transitioned to
    ``OUTCOME_UNKNOWN``; an interrupted operation is only classified when a
    persisted execution intent exists, and a missing execution record proves
    neither success nor failure.
    """
    if not _is_stale_placement(row):
        return False
    result = db.execute(
        update(GeniePendingOrder)
        .where(
            GeniePendingOrder.id == row.id,
            GeniePendingOrder.user_id == row.user_id,
            GeniePendingOrder.status == "PLACING",
        )
        .values(status="OUTCOME_UNKNOWN", last_error_code="PLACEMENT_INTERRUPTED")
    )
    if result.rowcount != 1:
        return False
    for intent in db.scalars(
        select(GenieToolExecution).where(
            GenieToolExecution.turn_id == row.turn_id,
            GenieToolExecution.tool_name == "place_order",
        )
    ).all():
        if intent.status != "STARTED":
            continue
        intent.status = "OUTCOME_UNKNOWN"
        intent.error_code = "PLACEMENT_INTERRUPTED"
        intent.completed_at = datetime.now(UTC)
    db.commit()
    return True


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


def begin_approval_audit(
    db: Session,
    *,
    row: GeniePendingOrder,
    action: str,
    request_id: uuid.UUID,
    now: datetime | None = None,
) -> GenieApprovalAudit:
    """Commit a correlated authenticated action before any placement attempt."""
    audit = GenieApprovalAudit(
        user_id=row.user_id,
        pending_order_id=row.id,
        conversation_id=row.conversation_id,
        turn_id=row.turn_id,
        action=action,
        outcome="PROCESSING",
        request_id=request_id,
        created_at=_utc(now or datetime.now(UTC)),
    )
    db.add(audit)
    db.commit()
    return audit


def finish_approval_audit(db: Session, *, audit_id: uuid.UUID, outcome: str) -> None:
    if outcome not in APPROVAL_AUDIT_OUTCOMES - {"ACCEPTED", "PROCESSING"}:
        raise ValueError("invalid terminal approval audit outcome")
    try:
        audit = db.scalar(
            select(GenieApprovalAudit).where(GenieApprovalAudit.id == audit_id).with_for_update()
        )
        if audit is None:
            raise RuntimeError("approval audit record disappeared")
        audit.outcome = outcome
        db.commit()
    except Exception:
        db.rollback()
        raise


def _audit_outcome_from_pending(row: GeniePendingOrder | None) -> str | None:
    """Derive an audit outcome from authoritative pending-order state only.

    Returns ``None`` when the persisted evidence cannot establish the result;
    the caller must then keep the audit explicitly unresolved (``PROCESSING``).
    An ambiguous placement (still ``PLACING`` or ``OUTCOME_UNKNOWN``) never
    becomes a failure.
    """
    if row is None:
        return None
    if row.status == "PLACED":
        return "PLACED"
    if row.status == "FAILED":
        return "PLACEMENT_FAILED"
    if row.status == "EXPIRED":
        return "EXPIRED"
    if row.status == "REJECTED":
        return "REJECTED"
    # PLACING, OUTCOME_UNKNOWN and active preview states are ambiguous: the
    # outcome cannot be established from the pending order alone.
    return None


def reconcile_pending_order_audit(
    db: Session, *, user_id: uuid.UUID, pending_order_id: uuid.UUID
) -> None:
    """Reconcile ``PROCESSING`` approval audits from persisted state.

    Idempotent: only audits still in ``PROCESSING`` are touched, and the
    outcome is recomputed from the authoritative pending-order row. No
    placement is retried and no confirmation or encrypted values are exposed.
    """
    audits = db.scalars(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == pending_order_id,
            GenieApprovalAudit.outcome == "PROCESSING",
        )
    ).all()
    for audit in audits:
        row = db.scalar(
            select(GeniePendingOrder).where(
                GeniePendingOrder.id == audit.pending_order_id,
                GeniePendingOrder.user_id == audit.user_id,
            )
        )
        outcome = _audit_outcome_from_pending(row)
        if outcome is None or outcome not in APPROVAL_AUDIT_OUTCOMES - {"ACCEPTED", "PROCESSING"}:
            continue
        audit.outcome = outcome
        db.commit()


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
    confirmation_id = ""
    mutation_started = False
    execution_started = False
    try:
        begin_tool_execution(
            db,
            turn_id=row.turn_id,
            call_key=placement_call_key,
            tool_name="place_order",
        )
        execution_started = True
        confirmation_id = _decrypt_confirmation(row)
        factory = gateway_factory or McpToolGateway
        gateway = factory(
            mcp_url=mcp_url if mcp_url is not None else settings.genie_mcp_url,
            bearer_token=bearer_token,
            timeout_seconds=settings.genie_mcp_timeout_seconds,
        )
        async with gateway:
            mutation_started = True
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
        if execution_started:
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
        terminal_status = "OUTCOME_UNKNOWN" if exc.outcome_unknown else "FAILED"
        row.status = terminal_status
        row.last_error_code = exc.code
        if execution_started:
            finish_tool_execution(
                db,
                turn_id=row.turn_id,
                call_key=placement_call_key,
                status=terminal_status,
                error_code=exc.code,
            )
        db.commit()
        if terminal_status == "OUTCOME_UNKNOWN":
            raise PendingOrderConflict("order placement outcome is unknown") from None
        raise PendingOrderConflict("order placement failed") from None
    except Exception:
        if not execution_started:
            db.rollback()
            raise
        terminal_status = "OUTCOME_UNKNOWN" if mutation_started else "FAILED"
        error_code = "MCP_UNAVAILABLE" if mutation_started else "APPROVAL_EXECUTION_FAILED"
        row.status = terminal_status
        row.last_error_code = error_code
        if execution_started:
            finish_tool_execution(
                db,
                turn_id=row.turn_id,
                call_key=placement_call_key,
                status=terminal_status,
                error_code=error_code,
            )
        db.commit()
        if mutation_started:
            raise PendingOrderConflict("order placement outcome is unknown") from None
        raise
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
    if row.status == "PLACED":
        # A duplicate acknowledgement after the placement completed: return the
        # authoritative placement result without calling placement again.
        return safe_pending_order(row)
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
