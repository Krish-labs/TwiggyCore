"""Genie BFF routes: secure browser sessions and conversation persistence."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.app.api.genie_security import (
    clear_session_cookie,
    get_genie_session,
    get_raw_session_id,
    require_browser_request_header,
    require_genie_csrf_read_session,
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
    GeniePendingOrderResponse,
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
from backend.app.services.genie_approvals import (
    PendingOrderConflict,
    PendingOrderNotFound,
    acknowledge_high_value,
    approve_pending_order,
    get_pending_order,
    reject_pending_order,
    safe_pending_order,
)
from backend.app.services.genie_conversations import (
    ConversationNotFoundError,
    append_event,
    create_conversation,
    get_conversation,
    list_conversations,
    list_events,
    list_messages,
)
from backend.app.services.genie_crypto import GenieCryptoError, get_token_cipher
from backend.app.services.genie_sessions import (
    authenticate_genie_session,
    create_genie_session,
    decrypt_session_token,
    find_session_by_raw_id,
    is_session_time_valid,
    revoke_genie_session,
)
from backend.app.services.genie_turns import (
    TurnBusyError,
    TurnConflictError,
    create_or_get_turn,
    finish_turn,
    recover_interrupted_turn,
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
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    """Run one conversational turn for the authenticated owner.

    Only a user message can be submitted. Assistant/tool messages and events are
    written exclusively by trusted internal services.
    """
    raw_session_id = get_raw_session_id(request)
    try:
        get_conversation(db, user_id=session.user_id, conversation_id=conversation_id)
    except ConversationNotFoundError:
        raise HTTPException(404, "Conversation not found") from None
    if not idempotency_key:
        raise HTTPException(400, "Idempotency-Key is required")
    key = idempotency_key
    try:
        turn, created = create_or_get_turn(
            db,
            user_id=session.user_id,
            conversation_id=conversation_id,
            idempotency_key=key,
            user_message=payload.content,
        )
        if not created:
            recover_interrupted_turn(db, turn)
            if turn.status in {"COMPLETED", "FAILED"} and isinstance(turn.result, dict):
                return GenieTurnResponse(**turn.result, turn_id=str(turn.id))
            if turn.status == "OUTCOME_UNKNOWN":
                return GenieTurnResponse(
                    conversation_id=str(conversation_id),
                    message="The turn outcome is unknown; no tool was retried.",
                    status="error",
                    error_code="OUTCOME_UNKNOWN",
                    turn_id=str(turn.id),
                )
            return GenieTurnResponse(
                conversation_id=str(conversation_id),
                message="This turn is still running. Reconnect to its stream with the same key.",
                status="in_progress",
                turn_id=str(turn.id),
            )
        result = await run_genie_turn(
            db,
            raw_session_id=raw_session_id or "",
            conversation_id=conversation_id,
            user_message=payload.content,
            turn_id=turn.id,
        )
        body = {
            "conversation_id": result.conversation_id,
            "message": result.message,
            "status": result.status,
            "error_code": result.error_code,
        }
        finish_turn(
            db,
            turn.id,
            status="FAILED" if result.status == "error" else "COMPLETED",
            result=body,
        )
    except GenieAgentError as exc:
        raise HTTPException(exc.status_code, exc.message) from None
    except TurnConflictError:
        raise HTTPException(409, "Idempotency key conflicts with a different request") from None
    except TurnBusyError:
        raise HTTPException(409, "Turn is already in progress") from None
    except ConversationNotFoundError:
        raise HTTPException(404, "Conversation not found") from None
    return GenieTurnResponse(
        conversation_id=result.conversation_id,
        message=result.message,
        status=result.status,
        error_code=result.error_code,
        turn_id=str(turn.id),
    )


def _pending_response(row) -> GeniePendingOrderResponse:
    safe = safe_pending_order(row)
    safe["expires_at"] = _as_utc(row.expires_at)
    return GeniePendingOrderResponse(**safe)


def _mcp_token_for_session(db: Session, request: Request, session: GenieSession) -> str:
    raw_session_id = get_raw_session_id(request)
    active = authenticate_genie_session(db, raw_session_id, touch=False, verify_token=True)
    if active is None or active.id != session.id:
        raise HTTPException(401, "Genie session required")
    try:
        return decrypt_session_token(active)
    except GenieCryptoError:
        raise HTTPException(401, "Genie session is invalid") from None


def _record_pending_order_error(db: Session, user_id: uuid.UUID, pending_order_id: uuid.UUID):
    try:
        row = get_pending_order(db, user_id=user_id, pending_order_id=pending_order_id)
    except PendingOrderNotFound:
        return
    if row.status in {"FAILED", "OUTCOME_UNKNOWN"}:
        append_event(
            db,
            user_id=user_id,
            conversation_id=row.conversation_id,
            event_type="error",
            payload={"pending_order_id": str(row.id), "code": row.last_error_code or row.status},
        )


@router.get(
    "/api/genie/pending-orders/{pending_order_id}",
    response_model=GeniePendingOrderResponse,
)
def get_genie_pending_order(
    pending_order_id: uuid.UUID,
    session: GenieSession = Depends(require_genie_csrf_read_session),
    db: Session = Depends(get_db),
):
    try:
        row = get_pending_order(db, user_id=session.user_id, pending_order_id=pending_order_id)
    except PendingOrderNotFound:
        raise HTTPException(404, "Pending order not found") from None
    return _pending_response(row)


@router.post(
    "/api/genie/pending-orders/{pending_order_id}/approve",
    response_model=GeniePendingOrderResponse,
)
async def approve_genie_pending_order(
    pending_order_id: uuid.UUID,
    request: Request,
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    try:
        before = get_pending_order(db, user_id=session.user_id, pending_order_id=pending_order_id)
    except PendingOrderNotFound:
        raise HTTPException(404, "Pending order not found") from None
    before_status = before.status
    try:
        await approve_pending_order(
            db,
            user_id=session.user_id,
            pending_order_id=pending_order_id,
            bearer_token=_mcp_token_for_session(db, request, session),
        )
    except PendingOrderNotFound:
        raise HTTPException(404, "Pending order not found") from None
    except PendingOrderConflict as exc:
        _record_pending_order_error(db, session.user_id, pending_order_id)
        raise HTTPException(409, str(exc)) from None
    row = get_pending_order(db, user_id=session.user_id, pending_order_id=pending_order_id)
    if row.status != before_status:
        event_type = (
            "high_value_ack_required" if row.status == "AWAITING_HIGH_VALUE_ACK" else "order_placed"
        )
        append_event(
            db,
            user_id=session.user_id,
            conversation_id=row.conversation_id,
            event_type=event_type,
            payload={
                "pending_order_id": str(row.id),
                "status": row.status,
                "total_paise": int(row.total_paise),
                "order_id": str(row.placed_order_id) if row.placed_order_id else None,
            },
        )
    return _pending_response(row)


@router.post(
    "/api/genie/pending-orders/{pending_order_id}/acknowledge-high-value",
    response_model=GeniePendingOrderResponse,
)
async def acknowledge_genie_pending_order(
    pending_order_id: uuid.UUID,
    request: Request,
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    try:
        await acknowledge_high_value(
            db,
            user_id=session.user_id,
            pending_order_id=pending_order_id,
            bearer_token=_mcp_token_for_session(db, request, session),
        )
    except PendingOrderNotFound:
        raise HTTPException(404, "Pending order not found") from None
    except PendingOrderConflict as exc:
        _record_pending_order_error(db, session.user_id, pending_order_id)
        raise HTTPException(409, str(exc)) from None
    row = get_pending_order(db, user_id=session.user_id, pending_order_id=pending_order_id)
    append_event(
        db,
        user_id=session.user_id,
        conversation_id=row.conversation_id,
        event_type="order_placed",
        payload={
            "pending_order_id": str(row.id),
            "status": row.status,
            "total_paise": int(row.total_paise),
            "order_id": str(row.placed_order_id) if row.placed_order_id else None,
        },
    )
    return _pending_response(row)


@router.post(
    "/api/genie/pending-orders/{pending_order_id}/reject",
    response_model=GeniePendingOrderResponse,
)
def reject_genie_pending_order(
    pending_order_id: uuid.UUID,
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    try:
        reject_pending_order(db, user_id=session.user_id, pending_order_id=pending_order_id)
    except PendingOrderNotFound:
        raise HTTPException(404, "Pending order not found") from None
    except PendingOrderConflict as exc:
        raise HTTPException(409, str(exc)) from None
    row = get_pending_order(db, user_id=session.user_id, pending_order_id=pending_order_id)
    append_event(
        db,
        user_id=session.user_id,
        conversation_id=row.conversation_id,
        event_type="order_rejected",
        payload={"pending_order_id": str(row.id), "status": row.status},
    )
    return _pending_response(row)


@router.post("/api/genie/conversations/{conversation_id}/messages/stream")
async def stream_genie_turn(
    conversation_id: uuid.UUID,
    payload: GenieTurnRequest,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: GenieSession = Depends(require_genie_csrf_session),
    db: Session = Depends(get_db),
):
    if not idempotency_key:
        raise HTTPException(400, "Idempotency-Key is required")
    try:
        turn, created = create_or_get_turn(
            db,
            user_id=session.user_id,
            conversation_id=conversation_id,
            idempotency_key=idempotency_key,
            user_message=payload.content,
        )
    except TurnConflictError:
        raise HTTPException(409, "Idempotency key conflicts with a different request") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except ConversationNotFoundError:
        raise HTTPException(404, "Conversation not found") from None
    if not created:
        recover_interrupted_turn(db, turn)

    bind = db.get_bind()
    session_factory = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)
    raw_session_id = get_raw_session_id(request) or ""
    start_sequence = 0
    last_event_id = request.headers.get("last-event-id")
    if last_event_id:
        try:
            start_sequence = int(last_event_id.rsplit(":", 1)[-1])
        except ValueError:
            raise HTTPException(400, "Last-Event-ID is invalid") from None
        if start_sequence < 0:
            raise HTTPException(400, "Last-Event-ID is invalid")

    async def run_and_persist():
        with session_factory() as worker_db:

            def persist(event_type: str, event_payload: dict):
                active = authenticate_genie_session(
                    worker_db,
                    raw_session_id,
                    touch=False,
                    verify_token=True,
                )
                if active is None or active.user_id != session.user_id:
                    raise GenieAgentError("SESSION_INVALID", "Genie session expired", 401)
                append_event(
                    worker_db,
                    user_id=session.user_id,
                    conversation_id=conversation_id,
                    event_type=event_type,
                    payload={**event_payload, "turn_id": str(turn.id)},
                )
                row = worker_db.get(type(turn), turn.id)
                if row is not None and row.status == "RUNNING":
                    row.updated_at = datetime.now(UTC)
                    worker_db.commit()

            try:
                persist("turn_started", {"conversation_id": str(conversation_id)})
                result = await run_genie_turn(
                    worker_db,
                    raw_session_id=raw_session_id,
                    conversation_id=conversation_id,
                    user_message=payload.content,
                    turn_id=turn.id,
                    event_callback=persist,
                )
                body = {
                    "conversation_id": result.conversation_id,
                    "message": result.message,
                    "status": result.status,
                    "error_code": result.error_code,
                }
                finish_turn(
                    worker_db,
                    turn.id,
                    status="FAILED" if result.status == "error" else "COMPLETED",
                    result=body,
                )
                persist("assistant_completed", {"status": result.status, "message": result.message})
            except Exception:
                finish_turn(
                    worker_db,
                    turn.id,
                    status="OUTCOME_UNKNOWN",
                    result={"status": "error", "error_code": "TURN_INTERRUPTED"},
                )
                try:
                    append_event(
                        worker_db,
                        user_id=session.user_id,
                        conversation_id=conversation_id,
                        event_type="error",
                        payload={"turn_id": str(turn.id), "code": "TURN_INTERRUPTED"},
                    )
                except Exception:
                    worker_db.rollback()

    task = asyncio.create_task(run_and_persist()) if created else None

    async def event_stream():
        sequence = start_sequence
        last_heartbeat = time.monotonic()
        try:
            while True:
                with session_factory() as poll_db:
                    active = authenticate_genie_session(
                        poll_db,
                        raw_session_id,
                        touch=False,
                        verify_token=True,
                    )
                    if active is None or active.user_id != session.user_id:
                        yield 'event: error\ndata: {"code":"SESSION_INVALID"}\n\n'
                        return
                    current_turn = poll_db.get(type(turn), turn.id)
                    if current_turn is not None:
                        recover_interrupted_turn(poll_db, current_turn)
                    rows = list_events(
                        poll_db,
                        user_id=session.user_id,
                        conversation_id=conversation_id,
                        after_sequence=sequence,
                        limit=100,
                    )
                    for row in rows:
                        sequence = int(row.sequence)
                        if not isinstance(row.payload, dict) or row.payload.get("turn_id") != str(
                            turn.id
                        ):
                            continue
                        envelope = {
                            "conversation_id": str(conversation_id),
                            "turn_id": str(turn.id),
                            "sequence": sequence,
                            "payload": row.payload,
                        }
                        yield (
                            f"id: {conversation_id}:{sequence}\n"
                            f"event: {row.event_type}\n"
                            "data: "
                            f"{json.dumps(envelope, ensure_ascii=False, separators=(',', ':'))}\n\n"
                        )
                    done = current_turn is None or current_turn.status != "RUNNING"
                    matching_rows = [
                        row
                        for row in rows
                        if isinstance(row.payload, dict)
                        and row.payload.get("turn_id") == str(turn.id)
                    ]
                    if done and not matching_rows:
                        return
                    if not matching_rows and time.monotonic() - last_heartbeat >= 15:
                        last_heartbeat = time.monotonic()
                        yield ": heartbeat\n\n"
                    elif matching_rows:
                        last_heartbeat = time.monotonic()
                if (
                    task is not None
                    and task.done()
                    and current_turn is not None
                    and current_turn.status == "RUNNING"
                ):
                    return
                await asyncio.sleep(0.1)
        finally:
            # A disconnect does not cancel a possibly in-flight mutation. The durable turn
            # continues and a retry with the same key can replay its persisted events.
            pass

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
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
