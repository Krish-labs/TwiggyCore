"""Server-side Genie BFF browser session lifecycle and token custody."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.models import GenieSession
from backend.app.services.accounts import mark_auth_token_revoked
from backend.app.services.genie_crypto import (
    GenieCryptoError,
    constant_time_equals,
    get_token_cipher,
    session_aad,
)

SESSION_ID_BYTES = 32
CSRF_TOKEN_BYTES = 32


@dataclass(frozen=True)
class CreatedGenieSession:
    session: GenieSession
    raw_session_id: str
    csrf_token: str


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def hash_session_id(raw_session_id: str) -> str:
    return hashlib.sha256(raw_session_id.encode("utf-8")).hexdigest()


def create_genie_session(
    db: Session,
    *,
    user_id: uuid.UUID,
    auth_token_id: uuid.UUID,
    twiggy_token: str,
    now: datetime | None = None,
    ttl_hours: int | None = None,
) -> CreatedGenieSession:
    cipher = get_token_cipher()
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    ttl = settings.genie_session_ttl_hours if ttl_hours is None else ttl_hours
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
        raise ValueError("session ttl_hours must be a positive integer")
    raw_session_id = secrets.token_urlsafe(SESSION_ID_BYTES)
    csrf_token = secrets.token_urlsafe(CSRF_TOKEN_BYTES)
    session_id = uuid.uuid4()
    nonce, ciphertext = cipher.encrypt(twiggy_token, aad=session_aad(session_id, user_id))
    row = GenieSession(
        id=session_id,
        user_id=user_id,
        auth_token_id=auth_token_id,
        session_token_hash=hash_session_id(raw_session_id),
        token_nonce=nonce,
        token_ciphertext=ciphertext,
        csrf_token=csrf_token,
        created_at=current,
        last_activity_at=current,
        expires_at=current + timedelta(hours=ttl),
    )
    db.add(row)
    try:
        db.commit()
        return CreatedGenieSession(
            session=row, raw_session_id=raw_session_id, csrf_token=csrf_token
        )
    except Exception:
        db.rollback()
        raise


def find_session_by_raw_id(
    db: Session, raw_session_id: str | None, *, for_update: bool = False
) -> GenieSession | None:
    if not isinstance(raw_session_id, str) or not raw_session_id:
        return None
    digest = hash_session_id(raw_session_id)
    stmt = select(GenieSession).where(GenieSession.session_token_hash == digest)
    if for_update:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if row is None or not constant_time_equals(row.session_token_hash, digest):
        return None
    return row


def is_session_time_valid(
    session: GenieSession,
    *,
    now: datetime | None = None,
    idle_timeout_minutes: int | None = None,
) -> bool:
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    idle = (
        settings.genie_session_idle_timeout_minutes
        if idle_timeout_minutes is None
        else idle_timeout_minutes
    )
    if session.revoked_at is not None:
        return False
    if _as_utc(session.expires_at) <= current:
        return False
    idle_deadline = _as_utc(session.last_activity_at) + timedelta(minutes=idle)
    if idle_deadline <= current:
        return False
    return True


def decrypt_session_token(session: GenieSession, *, cipher=None) -> str:
    token_cipher = cipher or get_token_cipher()
    return token_cipher.decrypt(
        session.token_nonce,
        session.token_ciphertext,
        aad=session_aad(session.id, session.user_id),
    )


def _underlying_token_is_valid(session: GenieSession, current: datetime) -> bool:
    token = session.auth_token
    if token is None:
        return False
    if token.revoked_at is not None:
        return False
    if _as_utc(token.expires_at) <= current:
        return False
    if token.user is None or token.user.account_status != "active":
        return False
    return True


def authenticate_genie_session(
    db: Session,
    raw_session_id: str | None,
    *,
    now: datetime | None = None,
    touch: bool = True,
    verify_token: bool = True,
    idle_timeout_minutes: int | None = None,
) -> GenieSession | None:
    session = find_session_by_raw_id(db, raw_session_id)
    if session is None:
        return None
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    if not is_session_time_valid(session, now=current, idle_timeout_minutes=idle_timeout_minutes):
        return None
    if not _underlying_token_is_valid(session, current):
        return None
    if verify_token:
        try:
            decrypt_session_token(session)
        except GenieCryptoError:
            return None
    if touch:
        session.last_activity_at = current
        db.commit()
    return session


def rotate_genie_session(
    db: Session,
    old_session: GenieSession,
    *,
    now: datetime | None = None,
    ttl_hours: int | None = None,
) -> CreatedGenieSession:
    """Revoke an existing session and create a rotated replacement for the same user."""
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    token = decrypt_session_token(old_session)
    user_id = old_session.user_id
    auth_token_id = old_session.auth_token_id
    if old_session.revoked_at is None:
        old_session.revoked_at = current
        db.commit()
    return create_genie_session(
        db,
        user_id=user_id,
        auth_token_id=auth_token_id,
        twiggy_token=token,
        now=current,
        ttl_hours=ttl_hours,
    )


def revoke_genie_session(
    db: Session,
    session: GenieSession,
    *,
    now: datetime | None = None,
    revoke_twiggy_token: bool = True,
) -> None:
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    if session.revoked_at is None:
        session.revoked_at = current
    if revoke_twiggy_token and session.auth_token is not None:
        mark_auth_token_revoked(session.auth_token, now=current)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
