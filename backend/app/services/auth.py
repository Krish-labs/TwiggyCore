"""Shared database-backed bearer-token authentication (Stage 5).

Used by both the existing FastAPI ``current_auth`` dependency and the MCP
Streamable HTTP auth middleware so there is one authentication implementation.
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.core.security import token_hash
from backend.app.models import AuthToken


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def authenticate_bearer_token(
    session: Session,
    raw_token: str,
    *,
    now: datetime | None = None,
) -> AuthToken | None:
    """Resolve an active user's non-revoked, unexpired token or return None.

    The lookup is an indexed SHA-256 digest equality lookup; no constant-time
    comparison guarantee is claimed. Security derives from token entropy and
    hash-at-rest storage. ``last_used_at`` update semantics match the existing
    REST dependency: the caller's session controls persistence.
    """
    if not isinstance(raw_token, str) or not raw_token:
        return None
    token = session.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash(raw_token)))
    current = now if now is not None else datetime.now(UTC)
    current_utc = _as_utc(current)
    if (
        token is None
        or token.revoked_at is not None
        or _as_utc(token.expires_at) <= current_utc
        or token.user.account_status != "active"
    ):
        return None
    token.last_used_at = current
    return token
