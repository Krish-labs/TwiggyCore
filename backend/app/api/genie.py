"""Genie BFF routes: secure browser sessions and conversation persistence."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.api.genie_security import (
    clear_session_cookie,
    get_genie_session,
    get_raw_session_id,
    require_browser_request_header,
    require_genie_csrf_session,
    set_session_cookie,
    validate_csrf,
    validate_origin,
)
from backend.app.api.routes import EvalPayload, Login, Registration, _rate_limit
from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.security import token_hash
from backend.app.models import AuthToken, GenieConversation, GenieSession, User
from backend.app.schemas.genie import (
    GenieConversationCreate,
    GenieConversationEventResponse,
    GenieConversationResponse,
    GenieMessageResponse,
    GenieSessionResponse,
    GenieTurnRequest,
    GenieTurnResponse,
)
from backend.app.services.accounts import (
    DuplicateAccountError,
    InvalidCredentialsError,
    authenticate_login,
    create_eval_identity,
    issue_token_for_user,
    register_identity,
)
from backend.app.services.genie_agent import GenieAgentError, run_genie_turn
from backend.app.services.genie_conversations import (
    ConversationNotFoundError,
    create_conversation,
    get_conversation,
    list_conversations,
    list_events,
    list_messages,
)
from backend.app.services.genie_crypto import GenieCryptoError, get_token_cipher
from backend.app.services.genie_sessions import (
    create_genie_session,
    find_session_by_raw_id,
    is_session_time_valid,
    revoke_genie_session,
)
from backend.app.services.profiles import validate_allergen_records

router = APIRouter()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _ensure_crypto_available() -> None:
    try:
        get_token_cipher()
    except GenieCryptoError:
        raise HTTPException(503, "Genie session service unavailable") from None


def _auth_token_for_raw(db: Session, raw_token: str) -> AuthToken:
    token = db.scalar(select(AuthToken).where(AuthToken.token_hash == token_hash(raw_token)))
    if token is None:
        raise HTTPException(503, "Genie session service unavailable")
    return token


def _session_response(db: Session, session: GenieSession) -> GenieSessionResponse:
    user = db.get(User, session.user_id)
    if user is None or user.profile is None:
        raise HTTPException(500, "Profile unavailable")
    profile = user.profile
    try:
        records = validate_allergen_records(db, user.id)
    except ValueError:
        raise HTTPException(500, "Inconsistent allergen profile") from None
    allergens = sorted({match.canonical_allergen for row in records for match in row.matches})
    return GenieSessionResponse(
        user_id=str(user.id),
        email=user.email,
        city=profile.city,
        diet=profile.diet,
        default_budget_paise=int(profile.default_budget_paise),
        allergens=allergens,
        session_expires_at=_as_utc(session.expires_at),
        csrf_token=session.csrf_token,
    )


def _revoke_existing_cookie_session(db: Session, request: Request) -> None:
    raw_session_id = get_raw_session_id(request)
    if not raw_session_id:
        return
    existing = find_session_by_raw_id(db, raw_session_id)
    if existing is not None:
        revoke_genie_session(db, existing, revoke_twiggy_token=True)


def _start_session(
    db: Session,
    response: Response,
    *,
    user_id: uuid.UUID,
    auth_token_id: uuid.UUID,
    raw_twiggy_token: str,
) -> GenieSessionResponse:
    try:
        created = create_genie_session(
            db,
            user_id=user_id,
            auth_token_id=auth_token_id,
            twiggy_token=raw_twiggy_token,
        )
    except GenieCryptoError:
        raise HTTPException(503, "Genie session service unavailable") from None
    set_session_cookie(response, created.raw_session_id)
    return _session_response(db, created.session)


@router.post("/api/genie/session/demo", response_model=GenieSessionResponse)
def create_demo_session(
    payload: EvalPayload,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    validate_origin(request)
    require_browser_request_header(request)
    _rate_limit(db, request, "genie_demo", settings.eval_rate_limit)
    _ensure_crypto_available()
    _revoke_existing_cookie_session(db, request)
    user, raw_token = create_eval_identity(db, payload)
    auth_token = _auth_token_for_raw(db, raw_token)
    return _start_session(
        db,
        response,
        user_id=user.id,
        auth_token_id=auth_token.id,
        raw_twiggy_token=raw_token,
    )


@router.post("/api/genie/session/register", status_code=201, response_model=GenieSessionResponse)
def register_genie_session(
    payload: Registration,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    validate_origin(request)
    require_browser_request_header(request)
    _rate_limit(db, request, "genie_register", settings.auth_rate_limit)
    _ensure_crypto_available()
    _revoke_existing_cookie_session(db, request)
    try:
        user = register_identity(db, payload)
    except DuplicateAccountError:
        raise HTTPException(409, "Account already exists") from None
    raw_token = issue_token_for_user(db, user)
    auth_token = _auth_token_for_raw(db, raw_token)
    return _start_session(
        db,
        response,
        user_id=user.id,
        auth_token_id=auth_token.id,
        raw_twiggy_token=raw_token,
    )


@router.post("/api/genie/session/login", response_model=GenieSessionResponse)
def login_genie_session(
    payload: Login,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    validate_origin(request)
    require_browser_request_header(request)
    _rate_limit(db, request, "genie_login", settings.auth_rate_limit)
    _ensure_crypto_available()
    _revoke_existing_cookie_session(db, request)
    try:
        user, raw_token = authenticate_login(db, payload)
    except InvalidCredentialsError:
        raise HTTPException(401, "Invalid email or password") from None
    auth_token = _auth_token_for_raw(db, raw_token)
    return _start_session(
        db,
        response,
        user_id=user.id,
        auth_token_id=auth_token.id,
        raw_twiggy_token=raw_token,
    )


@router.post("/api/genie/session/logout", status_code=204)
def logout_genie_session(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    validate_origin(request)
    raw_session_id = get_raw_session_id(request)
    if raw_session_id:
        session = find_session_by_raw_id(db, raw_session_id)
        if session is not None:
            active = is_session_time_valid(session)
            if active:
                validate_csrf(request, session)
            revoke_genie_session(db, session, revoke_twiggy_token=True)
    clear_session_cookie(response)
    return None


@router.get("/api/genie/session", response_model=GenieSessionResponse)
def get_current_genie_session(
    session: GenieSession = Depends(get_genie_session),
    db: Session = Depends(get_db),
):
    return _session_response(db, session)


@router.post(
    "/api/genie/conversations",
    status_code=201,
    response_model=GenieConversationResponse,
)
def create_genie_conversation(
    payload: GenieConversationCreate | None = None,
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    body = payload or GenieConversationCreate()
    try:
        conversation = create_conversation(db, user_id=session.user_id, title=body.title)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return _conversation_response(conversation)


@router.get("/api/genie/conversations", response_model=list[GenieConversationResponse])
def list_genie_conversations(
    limit: int = Query(default=50, ge=1, le=100),
    session: GenieSession = Depends(get_genie_session),
    db: Session = Depends(get_db),
):
    rows = list_conversations(db, user_id=session.user_id, limit=limit)
    return [_conversation_response(row) for row in rows]


@router.post(
    "/api/genie/conversations/{conversation_id}/messages",
    response_model=GenieTurnResponse,
)
async def create_genie_turn(
    conversation_id: uuid.UUID,
    payload: GenieTurnRequest,
    request: Request,
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    """Run one conversational turn for the authenticated owner.

    Only a user message can be submitted. Assistant/tool messages and events are
    written exclusively by trusted internal services.
    """
    raw_session_id = get_raw_session_id(request)
    try:
        result = await run_genie_turn(
            db,
            raw_session_id=raw_session_id or "",
            conversation_id=conversation_id,
            user_message=payload.content,
        )
    except GenieAgentError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    return GenieTurnResponse(
        conversation_id=result.conversation_id,
        message=result.message,
        status=result.status,
        error_code=result.error_code,
    )


@router.get(
    "/api/genie/conversations/{conversation_id}",
    response_model=GenieConversationResponse,
)
def get_genie_conversation(
    conversation_id: uuid.UUID,
    session: GenieSession = Depends(get_genie_session),
    db: Session = Depends(get_db),
):
    try:
        conversation = get_conversation(
            db, user_id=session.user_id, conversation_id=conversation_id
        )
    except ConversationNotFoundError:
        raise HTTPException(404, "Conversation not found") from None
    return _conversation_response(conversation)


@router.get(
    "/api/genie/conversations/{conversation_id}/messages",
    response_model=list[GenieMessageResponse],
)
def list_genie_messages(
    conversation_id: uuid.UUID,
    after_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=200, ge=1, le=500),
    session: GenieSession = Depends(get_genie_session),
    db: Session = Depends(get_db),
):
    try:
        rows = list_messages(
            db,
            user_id=session.user_id,
            conversation_id=conversation_id,
            after_sequence=after_sequence,
            limit=limit,
        )
    except ConversationNotFoundError:
        raise HTTPException(404, "Conversation not found") from None
    return [_message_response(row) for row in rows]


@router.get(
    "/api/genie/conversations/{conversation_id}/events",
    response_model=list[GenieConversationEventResponse],
)
def list_genie_events(
    conversation_id: uuid.UUID,
    after_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=500, ge=1, le=1000),
    session: GenieSession = Depends(get_genie_session),
    db: Session = Depends(get_db),
):
    try:
        rows = list_events(
            db,
            user_id=session.user_id,
            conversation_id=conversation_id,
            after_sequence=after_sequence,
            limit=limit,
        )
    except ConversationNotFoundError:
        raise HTTPException(404, "Conversation not found") from None
    return [_event_response(row) for row in rows]


def _conversation_response(row: GenieConversation) -> GenieConversationResponse:
    return GenieConversationResponse(
        id=str(row.id),
        title=row.title,
        created_at=_as_utc(row.created_at),
        updated_at=_as_utc(row.updated_at),
    )


def _message_response(row) -> GenieMessageResponse:
    return GenieMessageResponse(
        id=str(row.id),
        conversation_id=str(row.conversation_id),
        sequence=int(row.sequence),
        role=row.role,
        content=row.content,
        created_at=_as_utc(row.created_at),
    )


def _event_response(row) -> GenieConversationEventResponse:
    return GenieConversationEventResponse(
        id=str(row.id),
        conversation_id=str(row.conversation_id),
        sequence=int(row.sequence),
        event_type=row.event_type,
        payload=row.payload,
        created_at=_as_utc(row.created_at),
    )
