"""Shared Stage 2 account and bearer-token operations.

Both the existing REST authentication routes and the Genie BFF onboarding
routes call these functions so password verification, profile validation,
token generation, and logout/revocation have one implementation.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.security import (
    expiration,
    hash_password,
    issue_token,
    verify_password,
)
from backend.app.models import AuthToken, User, UserProfile
from backend.app.services.profiles import CITY_COORDINATES, persist_allergens


class DuplicateAccountError(RuntimeError):
    """Registration conflicts with an existing account."""


class InvalidCredentialsError(RuntimeError):
    """Login credentials do not match an active account."""


def profile_values(payload) -> dict:
    lat, lng = CITY_COORDINATES[payload.city]
    return dict(
        address=payload.address,
        city=payload.city,
        diet=payload.diet,
        default_budget_paise=payload.budget * 100,
        latitude=lat,
        longitude=lng,
    )


def _create_token_row(db: Session, user: User, hours: int) -> str:
    raw, digest = issue_token()
    db.add(AuthToken(user_id=user.id, token_hash=digest, expires_at=expiration(hours)))
    return raw


def _commit_or_rollback(db: Session) -> None:
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def create_eval_identity(db: Session, payload) -> tuple[User, str]:
    """Create the existing evaluation user/profile and issue a bearer token."""
    user = User(account_status="active")
    db.add(user)
    try:
        db.flush()
        db.add(UserProfile(user_id=user.id, **profile_values(payload)))
        persist_allergens(db, user.id, payload.allergens)
        raw = _create_token_row(db, user, settings.eval_token_lifetime_hours)
        db.commit()
        return user, raw
    except Exception:
        db.rollback()
        raise


def register_identity(db: Session, payload) -> User:
    email = payload.email.strip().casefold()
    user = User(email=email, password_hash=hash_password(payload.password), account_status="active")
    db.add(user)
    try:
        db.flush()
        db.add(UserProfile(user_id=user.id, **profile_values(payload)))
        persist_allergens(db, user.id, payload.allergens)
        db.commit()
        return user
    except IntegrityError:
        db.rollback()
        raise DuplicateAccountError("Account already exists") from None
    except Exception as exc:
        db.rollback()
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise DuplicateAccountError("Account already exists") from None
        raise


def authenticate_login(db: Session, payload) -> tuple[User, str]:
    user = db.scalar(select(User).where(User.email == payload.email.strip().casefold()))
    if (
        user is None
        or user.account_status != "active"
        or not verify_password(payload.password, user.password_hash or "")
    ):
        raise InvalidCredentialsError("Invalid email or password")
    raw = _create_token_row(db, user, settings.token_lifetime_hours)
    _commit_or_rollback(db)
    return user, raw


def issue_token_for_user(db: Session, user: User, *, hours: int | None = None) -> str:
    raw = _create_token_row(db, user, settings.token_lifetime_hours if hours is None else hours)
    _commit_or_rollback(db)
    return raw


def mark_auth_token_revoked(auth_token: AuthToken, *, now: datetime | None = None) -> None:
    """Set revoked_at once without committing; shared by REST and Genie logout."""
    if auth_token.revoked_at is None:
        auth_token.revoked_at = now if now is not None else datetime.now(UTC)


def revoke_auth_token(db: Session, auth_token: AuthToken, *, now: datetime | None = None) -> None:
    """Revoke a Twiggy bearer token using the existing logout semantics.

    Repeated calls are safe; an already-revoked token keeps its original
    revocation timestamp.
    """
    if auth_token.revoked_at is not None:
        return
    mark_auth_token_revoked(auth_token, now=now)
    _commit_or_rollback(db)
