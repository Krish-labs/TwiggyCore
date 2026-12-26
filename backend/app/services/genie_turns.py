"""Durable idempotency and write-ahead tool execution records for Genie turns."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import GenieToolExecution, GenieTurn
from backend.app.services.genie_conversations import _get_owned_conversation, append_event


class TurnConflictError(RuntimeError):
    """An idempotency key was reused for a different request."""


class TurnBusyError(RuntimeError):
    """An idempotent turn is already running and should be replayed/attached to."""


def request_digest(conversation_id: uuid.UUID, user_message: str) -> str:
    canonical = json.dumps(
        {"conversation_id": str(conversation_id), "message": user_message},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_or_get_turn(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    idempotency_key: str,
    user_message: str,
) -> tuple[GenieTurn, bool]:
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise ValueError("idempotency key is required")
    key = idempotency_key.strip()
    if len(key) > 128 or any(ord(char) < 33 for char in key):
        raise ValueError("idempotency key is invalid")
    _get_owned_conversation(db, user_id, conversation_id)
    digest = request_digest(conversation_id, user_message)
    row = db.scalar(
        select(GenieTurn).where(GenieTurn.user_id == user_id, GenieTurn.idempotency_key == key)
    )
    if row is not None:
        if row.request_hash != digest or row.conversation_id != conversation_id:
            raise TurnConflictError("idempotency key conflicts with a different request")
        return row, False
    row = GenieTurn(
        user_id=user_id,
        conversation_id=conversation_id,
        idempotency_key=key,
        request_hash=digest,
        status="RUNNING",
    )
    db.add(row)
    try:
        db.commit()
        return row, True
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(GenieTurn).where(GenieTurn.user_id == user_id, GenieTurn.idempotency_key == key)
        )
        if existing is None:
            raise
        if existing.request_hash != digest or existing.conversation_id != conversation_id:
            raise TurnConflictError("idempotency key conflicts with a different request") from None
        return existing, False


def get_existing_turn(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    idempotency_key: str,
    user_message: str,
) -> GenieTurn | None:
    """Find an idempotent replay without creating a turn row."""
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise ValueError("idempotency key is required")
    key = idempotency_key.strip()
    if len(key) > 128 or any(ord(char) < 33 for char in key):
        raise ValueError("idempotency key is invalid")
    row = db.scalar(
        select(GenieTurn).where(GenieTurn.user_id == user_id, GenieTurn.idempotency_key == key)
    )
    if row is not None and (
        row.request_hash != request_digest(conversation_id, user_message)
        or row.conversation_id != conversation_id
    ):
        raise TurnConflictError("idempotency key conflicts with a different request")
    return row


def begin_tool_execution(
    db: Session, *, turn_id: uuid.UUID, call_key: str, tool_name: str
) -> GenieToolExecution:
    row = db.scalar(
        select(GenieToolExecution)
        .where(
            GenieToolExecution.turn_id == turn_id,
            GenieToolExecution.call_key == call_key,
        )
        .with_for_update()
    )
    if row is not None:
        if row.status == "STARTED":
            row.status = "OUTCOME_UNKNOWN"
            row.error_code = "INTERRUPTED_MUTATION"
            row.completed_at = datetime.now(UTC)
            db.commit()
        raise TurnBusyError("tool execution already exists")
    row = GenieToolExecution(
        turn_id=turn_id,
        call_key=call_key,
        tool_name=tool_name,
        status="STARTED",
    )
    db.add(row)
    db.commit()
    return row


def finish_tool_execution(
    db: Session,
    *,
    turn_id: uuid.UUID,
    call_key: str,
    status: str,
    safe_result: dict | None = None,
    error_code: str | None = None,
) -> None:
    row = db.scalar(
        select(GenieToolExecution)
        .where(
            GenieToolExecution.turn_id == turn_id,
            GenieToolExecution.call_key == call_key,
        )
        .with_for_update()
    )
    if row is None or row.status != "STARTED":
        return
    row.status = status
    row.safe_result = safe_result
    row.error_code = error_code
    row.completed_at = datetime.now(UTC)
    db.commit()


def finish_turn(db: Session, turn_id: uuid.UUID, *, status: str, result: dict) -> None:
    row = db.scalar(select(GenieTurn).where(GenieTurn.id == turn_id).with_for_update())
    if row is None or row.status != "RUNNING":
        return
    row.status = status
    row.result = result
    row.updated_at = datetime.now(UTC)
    db.commit()


def recover_interrupted_turn(db: Session, turn: GenieTurn, *, now=None) -> bool:
    """Fail closed after a ten-minute execution lease; never replay a mutation."""
    if turn.status != "RUNNING":
        return False
    current = now or datetime.now(UTC)
    updated = turn.updated_at
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=UTC)
    if current - updated < timedelta(minutes=10):
        return False
    rows = db.scalars(
        select(GenieToolExecution)
        .where(GenieToolExecution.turn_id == turn.id, GenieToolExecution.status == "STARTED")
        .with_for_update()
    ).all()
    mutation_unknown = False
    for row in rows:
        row.status = "OUTCOME_UNKNOWN"
        row.error_code = "INTERRUPTED_MUTATION"
        row.completed_at = current
        if row.tool_name in {"add_to_cart", "preview_order", "cancel_order", "place_order"}:
            mutation_unknown = True
    turn.status = "OUTCOME_UNKNOWN" if mutation_unknown else "FAILED"
    turn.result = {"status": "error", "error_code": "TURN_INTERRUPTED"}
    turn.updated_at = current
    db.commit()
    append_event(
        db,
        user_id=turn.user_id,
        conversation_id=turn.conversation_id,
        event_type="error",
        payload={
            "turn_id": str(turn.id),
            "code": "OUTCOME_UNKNOWN" if mutation_unknown else "TURN_INTERRUPTED",
        },
        now=current,
    )
    return True


__all__ = [
    "TurnBusyError",
    "TurnConflictError",
    "begin_tool_execution",
    "create_or_get_turn",
    "finish_tool_execution",
    "finish_turn",
    "get_existing_turn",
    "recover_interrupted_turn",
]
