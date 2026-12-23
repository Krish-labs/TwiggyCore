"""Cookie, Origin, CSRF, and authenticated-session helpers for the Genie BFF."""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.models import GenieSession
from backend.app.services.genie_crypto import constant_time_equals
from backend.app.services.genie_sessions import authenticate_genie_session

GENIE_COOKIE_NAME = "twiggy_genie_session"
GENIE_CSRF_HEADER = "X-Genie-CSRF"
GENIE_REQUEST_HEADER = "X-Genie-Request"
GENIE_COOKIE_PATH = "/api/genie"


def get_raw_session_id(request: Request) -> str | None:
    value = request.cookies.get(GENIE_COOKIE_NAME)
    return value if isinstance(value, str) and value else None


def set_session_cookie(response: Response, raw_session_id: str) -> None:
    max_age = settings.genie_session_ttl_hours * 60 * 60
    response.set_cookie(
        key=GENIE_COOKIE_NAME,
        value=raw_session_id,
        max_age=max_age,
        path=GENIE_COOKIE_PATH,
        secure=settings.genie_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=GENIE_COOKIE_NAME,
        path=GENIE_COOKIE_PATH,
        secure=settings.genie_cookie_secure,
        httponly=True,
        samesite="lax",
    )


def _normalized_origin(value: str) -> str:
    return value.strip().rstrip("/")


def validate_origin(request: Request) -> str:
    """Reject state-changing browser requests from unapproved or missing origins."""
    origin = request.headers.get("origin")
    if not origin:
        raise HTTPException(403, "Origin not allowed")
    normalized = _normalized_origin(origin)
    allowed = {_normalized_origin(item) for item in settings.genie_allowed_origin_list}
    if normalized not in allowed:
        raise HTTPException(403, "Origin not allowed")
    return normalized


def require_browser_request_header(request: Request) -> None:
    """Require an explicit custom header on unauthenticated session bootstrap routes.

    Cross-site HTML forms cannot set custom headers. ``X-Genie-Request: 1`` is
    the documented primary header; standard AJAX and bootstrap CSRF header
    presence are accepted for client compatibility.
    """
    value = (request.headers.get(GENIE_REQUEST_HEADER) or "").strip().casefold()
    if value in {"1", "true", "yes"}:
        return
    if (request.headers.get("x-requested-with") or "").strip().casefold() == "xmlhttprequest":
        return
    if (request.headers.get(GENIE_CSRF_HEADER) or "").strip():
        return
    raise HTTPException(403, "Missing required browser request header")


def validate_csrf(request: Request, session: GenieSession) -> None:
    provided = request.headers.get(GENIE_CSRF_HEADER)
    if not constant_time_equals(provided, session.csrf_token):
        raise HTTPException(403, "Invalid CSRF token")


def get_genie_session(
    request: Request,
    db: Session = Depends(get_db),
) -> GenieSession:
    raw_session_id = get_raw_session_id(request)
    session = authenticate_genie_session(db, raw_session_id)
    if session is None:
        raise HTTPException(401, "Genie session required")
    return session


def require_genie_csrf_session(
    request: Request,
    session: GenieSession = Depends(get_genie_session),
) -> GenieSession:
    validate_origin(request)
    validate_csrf(request, session)
    return session


def require_genie_csrf_read_session(
    request: Request,
    session: GenieSession = Depends(get_genie_session),
) -> GenieSession:
    """Authenticate a protected read while accounting for browser GET headers.

    Browsers omit Origin on same-origin GET/HEAD requests. Use an allowed Referer
    origin when present, or same-origin Fetch Metadata when a strict referrer policy
    removed it. The session CSRF token remains required in either case.
    """
    origin = request.headers.get("origin")
    if origin:
        validate_origin(request)
    else:
        referer = request.headers.get("referer")
        allowed = {_normalized_origin(item) for item in settings.genie_allowed_origin_list}
        referer_origin = None
        if referer:
            parsed = urlsplit(referer)
            if parsed.scheme in {"http", "https"} and parsed.netloc and not parsed.username:
                referer_origin = f"{parsed.scheme}://{parsed.netloc}"
        if referer_origin is not None:
            if _normalized_origin(referer_origin) not in allowed:
                raise HTTPException(403, "Origin not allowed")
        elif request.headers.get("sec-fetch-site", "").casefold() != "same-origin":
            raise HTTPException(403, "Origin not allowed")
    validate_csrf(request, session)
    return session
