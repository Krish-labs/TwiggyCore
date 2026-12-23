"""Owner-scoped Genie conversation, message, and event persistence."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models import GenieConversation, GenieConversationEvent, GenieMessage

MESSAGE_ROLES = frozenset({"system", "user", "assistant", "tool"})
EVENT_TYPES_MAX_LENGTH = 64
_FORBIDDEN_EVENT_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "authorization",
    "confirmation_id",
    "confirmation_secret",
    "csrf",
    "ciphertext",
    "nonce",
    "encryption_key",
    "session_id",
    "session_token",
)
_FORBIDDEN_EVENT_KEYS = frozenset(
    {
        "nonce",
        "csrf",
        "secret",
        "token",
        "password",
        "session_id",
        "authorization",
        "api_key",
        "confirmation_id",
    }
)


class ConversationNotFoundError(RuntimeError):
    """Conversation is absent or not owned by the authenticated user."""


class InvalidMessageError(ValueError):
    """Message role/content failed validation."""


class InvalidEventError(ValueError):
    """Conversation event type or payload failed validation."""


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _normalize_title(title: str | None) -> str | None:
    if title is None:
        return None
    if not isinstance(title, str):
        raise ValueError("title must be a string")
    cleaned = " ".join(title.split())
    if not cleaned:
        return None
    if len(cleaned) > 200:
        raise ValueError("title must be at most 200 characters")
    return cleaned


def _get_owned_conversation(
    db: Session,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    lock: bool = False,
) -> GenieConversation:
    stmt = select(GenieConversation).where(
        GenieConversation.id == conversation_id,
        GenieConversation.user_id == user_id,
    )
    if lock:
        stmt = stmt.with_for_update()
    conversation = db.scalar(stmt)
    if conversation is None:
        raise ConversationNotFoundError("Conversation not found")
    return conversation


def create_conversation(
    db: Session,
    *,
    user_id: uuid.UUID,
    title: str | None = None,
    now: datetime | None = None,
) -> GenieConversation:
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    conversation = GenieConversation(
        user_id=user_id,
        title=_normalize_title(title),
        created_at=current,
        updated_at=current,
    )
    db.add(conversation)
    try:
        db.commit()
        return conversation
    except Exception:
        db.rollback()
        raise


def list_conversations(
    db: Session, *, user_id: uuid.UUID, limit: int = 50
) -> list[GenieConversation]:
    bounded = max(1, min(int(limit), 100))
    return list(
        db.scalars(
            select(GenieConversation)
            .where(GenieConversation.user_id == user_id)
            .order_by(GenieConversation.updated_at.desc(), GenieConversation.created_at.desc())
            .limit(bounded)
        ).all()
    )


def get_conversation(
    db: Session, *, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> GenieConversation:
    return _get_owned_conversation(db, user_id, conversation_id)


def list_messages(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    after_sequence: int | None = None,
    limit: int = 200,
) -> list[GenieMessage]:
    _get_owned_conversation(db, user_id, conversation_id)
    stmt = select(GenieMessage).where(GenieMessage.conversation_id == conversation_id)
    if after_sequence is not None:
        stmt = stmt.where(GenieMessage.sequence > after_sequence)
    bounded = max(1, min(int(limit), 500))
    return list(db.scalars(stmt.order_by(GenieMessage.sequence.asc()).limit(bounded)).all())


def list_recent_messages(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    limit: int = 20,
) -> list[GenieMessage]:
    """Return the most recent messages for an owned conversation, oldest first."""
    _get_owned_conversation(db, user_id, conversation_id)
    bounded = max(1, min(int(limit), 100))
    rows = list(
        db.scalars(
            select(GenieMessage)
            .where(GenieMessage.conversation_id == conversation_id)
            .order_by(GenieMessage.sequence.desc())
            .limit(bounded)
        ).all()
    )
    rows.reverse()
    return rows


def list_events(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    after_sequence: int | None = None,
    limit: int = 500,
) -> list[GenieConversationEvent]:
    _get_owned_conversation(db, user_id, conversation_id)
    stmt = select(GenieConversationEvent).where(
        GenieConversationEvent.conversation_id == conversation_id
    )
    if after_sequence is not None:
        stmt = stmt.where(GenieConversationEvent.sequence > after_sequence)
    bounded = max(1, min(int(limit), 1000))
    return list(
        db.scalars(stmt.order_by(GenieConversationEvent.sequence.asc()).limit(bounded)).all()
    )


def _next_message_sequence(db: Session, conversation_id: uuid.UUID) -> int:
    current_max = db.scalar(
        select(func.coalesce(func.max(GenieMessage.sequence), 0)).where(
            GenieMessage.conversation_id == conversation_id
        )
    )
    return int(current_max or 0) + 1


def append_message(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    role: str,
    content: str,
    now: datetime | None = None,
) -> GenieMessage:
    """Internal persistence helper for later agent phases; no HTTP append route."""
    if role not in MESSAGE_ROLES:
        raise InvalidMessageError("unsupported message role")
    if not isinstance(content, str) or not content.strip():
        raise InvalidMessageError("message content must be non-empty")
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    for attempt in range(3):
        try:
            conversation = _get_owned_conversation(db, user_id, conversation_id, lock=True)
            message = GenieMessage(
                conversation_id=conversation_id,
                sequence=_next_message_sequence(db, conversation_id),
                role=role,
                content=content,
                created_at=current,
            )
            db.add(message)
            conversation.updated_at = current
            db.commit()
            return message
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise
    raise RuntimeError("unreachable")


def _next_event_sequence(db: Session, conversation_id: uuid.UUID) -> int:
    current_max = db.scalar(
        select(func.coalesce(func.max(GenieConversationEvent.sequence), 0)).where(
            GenieConversationEvent.conversation_id == conversation_id
        )
    )
    return int(current_max or 0) + 1


def _validate_event_type(event_type: str) -> str:
    if not isinstance(event_type, str):
        raise InvalidEventError("event_type must be a string")
    cleaned = event_type.strip()
    if not cleaned or len(cleaned) > EVENT_TYPES_MAX_LENGTH:
        raise InvalidEventError("event_type must be 1..64 characters")
    if any(not (char.isalnum() or char in "_.:-") for char in cleaned):
        raise InvalidEventError("event_type contains unsupported characters")
    return cleaned


def _key_is_sensitive(key: str) -> bool:
    lowered = key.casefold()
    if lowered in _FORBIDDEN_EVENT_KEYS:
        return True
    return any(part in lowered for part in _FORBIDDEN_EVENT_KEY_PARTS)


def sanitize_event_payload(payload) -> object:
    if isinstance(payload, dict):
        cleaned = {}
        for key, value in payload.items():
            if not isinstance(key, str) or not key:
                raise InvalidEventError("event payload keys must be non-empty strings")
            if _key_is_sensitive(key):
                raise InvalidEventError("event payload contains a sensitive field")
            cleaned[key] = sanitize_event_payload(value)
        return cleaned
    if isinstance(payload, list):
        return [sanitize_event_payload(item) for item in payload]
    if isinstance(payload, (str, int, float, bool)) or payload is None:
        return payload
    raise InvalidEventError("event payload must contain JSON-compatible values")


def append_event(
    db: Session,
    *,
    user_id: uuid.UUID,
    conversation_id: uuid.UUID,
    event_type: str,
    payload,
    now: datetime | None = None,
) -> GenieConversationEvent:
    """Internal append helper for future agent/tool visibility; no HTTP append route."""
    cleaned_type = _validate_event_type(event_type)
    cleaned_payload = sanitize_event_payload(payload)
    try:
        json.dumps(cleaned_payload, allow_nan=False)
    except (TypeError, ValueError):
        raise InvalidEventError("event payload is not valid JSON") from None
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    for attempt in range(3):
        try:
            conversation = _get_owned_conversation(db, user_id, conversation_id, lock=True)
            event = GenieConversationEvent(
                conversation_id=conversation_id,
                sequence=_next_event_sequence(db, conversation_id),
                event_type=cleaned_type,
                payload=cleaned_payload,
                created_at=current,
            )
            db.add(event)
            conversation.updated_at = current
            db.commit()
            return event
        except IntegrityError:
            db.rollback()
            if attempt == 2:
                raise
    raise RuntimeError("unreachable")
