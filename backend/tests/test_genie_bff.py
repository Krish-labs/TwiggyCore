import base64
import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.api.genie_security import (
    GENIE_COOKIE_NAME,
    clear_session_cookie,
    set_session_cookie,
)
from backend.app.core.config import settings
from backend.app.core.security import token_hash
from backend.app.models import (
    AuthToken,
    GenieConversationEvent,
    GenieMessage,
    GenieSession,
    User,
)
from backend.app.services.genie_conversations import (
    ConversationNotFoundError,
    InvalidEventError,
    InvalidMessageError,
    append_event,
    append_message,
    list_conversations,
    list_events,
    list_messages,
)
from backend.app.services.genie_crypto import (
    GenieTokenDecryptionError,
    TokenCipher,
    session_aad,
)
from backend.app.services.genie_sessions import (
    authenticate_genie_session,
    create_genie_session,
    decrypt_session_token,
    find_session_by_raw_id,
    rotate_genie_session,
)

TEST_GENIE_KEY_BYTES = b"g" * 32
TEST_GENIE_KEY = base64.b64encode(TEST_GENIE_KEY_BYTES).decode("ascii")
ORIGIN_HEADERS = {"Origin": "http://testserver", "X-Genie-Request": "1"}
DEMO_PAYLOAD = {
    "diet": "veg",
    "allergens": ["dairy"],
    "city": "Pune",
    "budget": 500,
}


@pytest.fixture(autouse=True)
def genie_test_settings(monkeypatch):
    monkeypatch.setattr(settings, "genie_token_encryption_key", TEST_GENIE_KEY)
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(
        settings, "genie_allowed_origins", "http://testserver,http://localhost:5173"
    )
    monkeypatch.setattr(settings, "genie_session_ttl_hours", 24)
    monkeypatch.setattr(settings, "genie_session_idle_timeout_minutes", 120)
    monkeypatch.setattr(settings, "eval_rate_limit", 1000)
    monkeypatch.setattr(settings, "auth_rate_limit", 1000)


def _cookie_value(response) -> str | None:
    header = response.headers.get("set-cookie", "")
    match = re.search(rf"{GENIE_COOKIE_NAME}=([^;]*)", header)
    return match.group(1) if match else None


def _demo(client, **overrides):
    payload = {**DEMO_PAYLOAD, **overrides}
    return client.post("/api/genie/session/demo", json=payload, headers=ORIGIN_HEADERS)


def _demo_session(client) -> tuple[dict, str]:
    response = _demo(client)
    assert response.status_code == 200, response.text
    raw_cookie = _cookie_value(response)
    assert raw_cookie
    return response.json(), raw_cookie


def _conversation(client, csrf: str, title: str | None = "Chat"):
    headers = {"Origin": "http://testserver", "X-Genie-CSRF": csrf}
    body = {} if title is None else {"title": title}
    return client.post("/api/genie/conversations", json=body, headers=headers)


def test_cookie_attributes_and_clearing():
    response = Response()
    set_session_cookie(response, "opaque-value")
    header = response.headers["set-cookie"]
    assert header.startswith(f"{GENIE_COOKIE_NAME}=opaque-value")
    assert "HttpOnly" in header
    assert "SameSite=lax" in header or "samesite=lax" in header.lower()
    assert "Path=/api/genie" in header
    assert "Max-Age=86400" in header
    assert "Domain=" not in header
    assert "Secure" not in header

    response = Response()
    clear_session_cookie(response)
    header = response.headers["set-cookie"]
    assert header.startswith(f"{GENIE_COOKIE_NAME}=")
    assert "Path=/api/genie" in header
    assert "Max-Age=0" in header or "expires=" in header.lower()


def test_production_cookie_helper_marks_secure(monkeypatch):
    monkeypatch.setattr(settings, "genie_cookie_secure", True)
    response = Response()
    set_session_cookie(response, "opaque-value")
    assert "Secure" in response.headers["set-cookie"]
    cleared = Response()
    clear_session_cookie(cleared)
    assert "Secure" in cleared.headers["set-cookie"]


def test_demo_session_returns_safe_profile_and_cookie(client, session):
    response = _demo(client)
    assert response.status_code == 200
    body = response.json()
    assert body["authenticated"] is True
    assert body["city"] == "Pune"
    assert body["diet"] == "veg"
    assert body["default_budget_paise"] == 50000
    assert body["allergens"] == ["dairy"]
    assert body["csrf_token"]
    assert "token" not in body
    assert "session_id" not in body
    assert "confirmation_id" not in body
    assert "ciphertext" not in body
    raw_cookie = _cookie_value(response)
    assert raw_cookie and raw_cookie not in response.text
    header = response.headers["set-cookie"]
    assert "HttpOnly" in header
    assert "Path=/api/genie" in header
    assert "samesite=lax" in header.lower()
    assert "Domain=" not in header

    session.expire_all()
    stored = session.scalar(select(GenieSession))
    assert stored is not None
    assert stored.session_token_hash == hashlib.sha256(raw_cookie.encode()).hexdigest()
    assert stored.session_token_hash != raw_cookie
    assert raw_cookie not in stored.session_token_hash
    assert stored.revoked_at is None
    assert stored.expires_at > stored.created_at


def test_browser_session_identifier_never_stored_and_token_is_encrypted(client, session):
    response = _demo(client)
    raw_cookie = _cookie_value(response)
    session.expire_all()
    stored = session.scalar(select(GenieSession))
    assert raw_cookie not in session.scalar(
        select(GenieSession.session_token_hash).where(GenieSession.id == stored.id)
    )
    ciphertext = bytes(stored.token_ciphertext)
    assert len(ciphertext) > 0
    assert len(bytes(stored.token_nonce)) == 12
    assert len(ciphertext) != 64
    token = session.get(AuthToken, stored.auth_token_id)
    assert token is not None
    cipher = TokenCipher.from_setting(TEST_GENIE_KEY)
    plaintext = cipher.decrypt(
        bytes(stored.token_nonce),
        ciphertext,
        aad=session_aad(stored.id, stored.user_id),
    )
    assert token_hash(plaintext) == token.token_hash
    assert plaintext.encode() not in ciphertext


def test_token_cipher_wrong_key_tampering_and_aad_fail_safely():
    cipher = TokenCipher(TEST_GENIE_KEY_BYTES)
    aad = b"genie-session:a:b"
    nonce, ciphertext = cipher.encrypt("super-secret-token", aad=aad)
    assert cipher.decrypt(nonce, ciphertext, aad=aad) == "super-secret-token"
    assert cipher.encrypt("super-secret-token", aad=aad)[0] != nonce

    wrong_key = TokenCipher(b"w" * 32)
    with pytest.raises(GenieTokenDecryptionError):
        wrong_key.decrypt(nonce, ciphertext, aad=aad)
    tampered = bytearray(ciphertext)
    tampered[0] ^= 0xFF
    with pytest.raises(GenieTokenDecryptionError):
        cipher.decrypt(nonce, bytes(tampered), aad=aad)
    with pytest.raises(GenieTokenDecryptionError):
        cipher.decrypt(nonce, ciphertext, aad=b"other-context")
    with pytest.raises(GenieTokenDecryptionError):
        cipher.decrypt(b"short", ciphertext, aad=aad)


def test_corrupted_ciphertext_rejects_authenticated_session(client, session):
    body, _raw_cookie = _demo_session(client)
    assert client.get("/api/genie/session").status_code == 200
    stored = session.scalar(select(GenieSession))
    tampered = bytearray(stored.token_ciphertext)
    tampered[-1] ^= 0xFF
    stored.token_ciphertext = bytes(tampered)
    session.commit()
    response = client.get("/api/genie/session")
    assert response.status_code == 401
    assert body["user_id"]


def test_missing_encryption_key_fails_session_creation_safely(client, monkeypatch):
    monkeypatch.setattr(settings, "genie_token_encryption_key", None)
    response = _demo(client)
    assert response.status_code == 503
    assert "token" not in response.text.lower()
    assert "key" not in response.text.lower()


def test_expired_and_idle_sessions_are_rejected(client, session):
    _body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    now = datetime.now(UTC).replace(tzinfo=None)
    stored.created_at = now - timedelta(hours=2)
    stored.last_activity_at = now - timedelta(hours=1)
    stored.expires_at = now - timedelta(minutes=1)
    session.commit()
    assert client.get("/api/genie/session").status_code == 401
    assert authenticate_genie_session(session, raw_cookie) is None


def test_idle_timeout_rejects_session_before_absolute_expiry(client, session):
    _body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    now = datetime.now(UTC).replace(tzinfo=None)
    stored.created_at = now - timedelta(hours=3)
    stored.last_activity_at = now - timedelta(hours=3)
    stored.expires_at = now + timedelta(hours=20)
    session.commit()
    assert authenticate_genie_session(session, raw_cookie) is None
    assert client.get("/api/genie/session").status_code == 401


def test_revoked_session_is_rejected_even_with_cookie(client, session):
    body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    stored.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    session.commit()
    assert authenticate_genie_session(session, raw_cookie) is None
    response = client.get("/api/genie/session")
    assert response.status_code == 401
    assert body["user_id"]


def test_session_rotation_invalidates_previous_session(client, session):
    body, old_cookie = _demo_session(client)
    session.expire_all()
    old_session = find_session_by_raw_id(session, old_cookie)
    assert old_session is not None
    rotated = rotate_genie_session(session, old_session)
    session.expire_all()
    assert old_session.revoked_at is not None
    assert authenticate_genie_session(session, old_cookie) is None
    assert authenticate_genie_session(session, rotated.raw_session_id) is not None
    assert (
        client.get("/api/genie/session", cookies={GENIE_COOKIE_NAME: old_cookie}).status_code == 401
    )
    new_response = client.get(
        "/api/genie/session", cookies={GENIE_COOKIE_NAME: rotated.raw_session_id}
    )
    assert new_response.status_code == 200
    assert new_response.json()["user_id"] == body["user_id"]
    assert new_response.json()["csrf_token"] != old_session.csrf_token


def test_login_rotates_previous_cookie_session_and_uses_existing_password_logic(client, session):
    email = f"genie-{uuid.uuid4().hex[:8]}@example.invalid"
    payload = {
        "email": email,
        "password": "correct-horse-battery-staple",
        "address": "1 Test Street",
        "diet": "veg",
        "allergens": [],
        "city": "Pune",
        "budget": 500,
    }
    register = client.post("/api/genie/session/register", json=payload, headers=ORIGIN_HEADERS)
    assert register.status_code == 201
    first_cookie = _cookie_value(register)
    first_session = session.scalar(select(GenieSession).order_by(GenieSession.created_at))
    assert first_session is not None

    login = client.post(
        "/api/genie/session/login",
        json={"email": email, "password": payload["password"]},
        headers=ORIGIN_HEADERS,
    )
    assert login.status_code == 200
    second_cookie = _cookie_value(login)
    assert second_cookie and second_cookie != first_cookie
    session.expire_all()
    sessions = list(session.scalars(select(GenieSession).order_by(GenieSession.created_at)).all())
    assert len(sessions) == 2
    assert sessions[0].revoked_at is not None
    assert sessions[1].revoked_at is None
    assert (
        client.get("/api/genie/session", cookies={GENIE_COOKIE_NAME: first_cookie}).status_code
        == 401
    )
    assert (
        client.get("/api/genie/session", cookies={GENIE_COOKIE_NAME: second_cookie}).status_code
        == 200
    )
    # Existing REST login accepts the account created through the BFF wrapper.
    rest_login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": payload["password"]},
    )
    assert rest_login.status_code == 200
    assert rest_login.json()["token"]


def test_login_and_register_fail_without_creating_session(client, session):
    email = f"genie-{uuid.uuid4().hex[:8]}@example.invalid"
    payload = {
        "email": email,
        "password": "correct-horse-battery-staple",
        "address": "1 Test Street",
        "diet": "veg",
        "allergens": [],
        "city": "Pune",
        "budget": 500,
    }
    before = session.query(GenieSession).count()
    bad_login = client.post(
        "/api/genie/session/login",
        json={"email": "missing@example.invalid", "password": "wrong-password-value"},
        headers=ORIGIN_HEADERS,
    )
    assert bad_login.status_code == 401
    assert session.query(GenieSession).count() == before
    assert _cookie_value(bad_login) in (None, "")
    first = client.post("/api/genie/session/register", json=payload, headers=ORIGIN_HEADERS)
    assert first.status_code == 201
    before = session.query(GenieSession).count()
    duplicate = client.post("/api/genie/session/register", json=payload, headers=ORIGIN_HEADERS)
    assert duplicate.status_code == 409
    assert session.query(GenieSession).count() == before


def test_logout_revokes_session_and_twiggy_token_and_is_idempotent(client, session):
    body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    auth_token = session.get(AuthToken, stored.auth_token_id)
    response = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
    )
    assert response.status_code == 204
    assert _cookie_value(response) in (None, "", '""')
    assert "Max-Age=0" in response.headers.get("set-cookie", "") or "expires=" in (
        response.headers.get("set-cookie", "").lower()
    )
    session.expire_all()
    stored = session.get(GenieSession, stored.id)
    auth_token = session.get(AuthToken, auth_token.id)
    assert stored.revoked_at is not None
    assert auth_token.revoked_at is not None
    assert (
        client.get("/api/genie/session", cookies={GENIE_COOKIE_NAME: raw_cookie}).status_code == 401
    )
    repeat = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver"},
    )
    assert repeat.status_code == 204
    stale = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver"},
        cookies={GENIE_COOKIE_NAME: raw_cookie},
    )
    assert stale.status_code == 204


def test_logout_with_already_revoked_twiggy_token_still_revokes_genie_session(client, session):
    body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    auth_token = session.get(AuthToken, stored.auth_token_id)
    auth_token.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    session.commit()
    response = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
        cookies={GENIE_COOKIE_NAME: raw_cookie},
    )
    assert response.status_code == 204
    session.expire_all()
    assert session.get(GenieSession, stored.id).revoked_at is not None


def test_origin_and_browser_header_rejections_and_allowed_origin(client, session):
    missing_origin = client.post("/api/genie/session/demo", json=DEMO_PAYLOAD)
    assert missing_origin.status_code == 403
    disallowed = client.post(
        "/api/genie/session/demo",
        json=DEMO_PAYLOAD,
        headers={"Origin": "https://evil.example", "X-Genie-Request": "1"},
    )
    assert disallowed.status_code == 403
    missing_header = client.post(
        "/api/genie/session/demo",
        json=DEMO_PAYLOAD,
        headers={"Origin": "http://testserver"},
    )
    assert missing_header.status_code == 403
    assert session.query(GenieSession).count() == 0
    allowed = _demo(client)
    assert allowed.status_code == 200


def test_csrf_required_for_authenticated_state_changes(client):
    body, _raw_cookie = _demo_session(client)
    missing = client.post(
        "/api/genie/conversations",
        json={"title": "x"},
        headers={"Origin": "http://testserver"},
    )
    assert missing.status_code == 403
    wrong = client.post(
        "/api/genie/conversations",
        json={"title": "x"},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": "wrong"},
    )
    assert wrong.status_code == 403
    bad_origin = client.post(
        "/api/genie/conversations",
        json={"title": "x"},
        headers={"Origin": "https://evil.example", "X-Genie-CSRF": body["csrf_token"]},
    )
    assert bad_origin.status_code == 403
    allowed = _conversation(client, body["csrf_token"])
    assert allowed.status_code == 201


def test_conversation_persistence_ownership_and_ordering(client, session):
    owner_body, _ = _demo_session(client)
    created = _conversation(client, owner_body["csrf_token"], title="  Dinner   plan ")
    assert created.status_code == 201
    conversation = created.json()
    assert conversation["title"] == "Dinner plan"
    assert "user_id" not in conversation
    conversation_id = uuid.UUID(conversation["id"])
    owner_id = uuid.UUID(owner_body["user_id"])
    session.expire_all()
    message_one = append_message(
        session,
        user_id=owner_id,
        conversation_id=conversation_id,
        role="user",
        content="Find dinner",
    )
    message_two = append_message(
        session,
        user_id=owner_id,
        conversation_id=conversation_id,
        role="assistant",
        content="Here are options",
    )
    event_one = append_event(
        session,
        user_id=owner_id,
        conversation_id=conversation_id,
        event_type="conversation.created",
        payload={"source": "test"},
    )
    event_two = append_event(
        session,
        user_id=owner_id,
        conversation_id=conversation_id,
        event_type="tool.started",
        payload={"tool": "search_restaurants", "requires_high_value_confirmation": False},
    )
    assert [message_one.sequence, message_two.sequence] == [1, 2]
    assert [event_one.sequence, event_two.sequence] == [1, 2]

    listed = client.get("/api/genie/conversations")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [conversation["id"]]
    detail = client.get(f"/api/genie/conversations/{conversation_id}")
    assert detail.status_code == 200
    messages = client.get(f"/api/genie/conversations/{conversation_id}/messages")
    assert messages.status_code == 200
    assert [item["sequence"] for item in messages.json()] == [1, 2]
    assert [item["role"] for item in messages.json()] == ["user", "assistant"]
    events = client.get(f"/api/genie/conversations/{conversation_id}/events")
    assert events.status_code == 200
    assert [item["sequence"] for item in events.json()] == [1, 2]
    assert events.json()[1]["payload"]["tool"] == "search_restaurants"
    after = client.get(
        f"/api/genie/conversations/{conversation_id}/events", params={"after_sequence": 1}
    )
    assert after.status_code == 200
    assert [item["sequence"] for item in after.json()] == [2]

    # A second user cannot read or enumerate the first user's conversation.
    client.cookies.clear()
    other = _demo(client)
    assert other.status_code == 200
    other_body = other.json()
    assert other_body["user_id"] != owner_body["user_id"]
    assert client.get("/api/genie/conversations").json() == []
    for path in (
        f"/api/genie/conversations/{conversation_id}",
        f"/api/genie/conversations/{conversation_id}/messages",
        f"/api/genie/conversations/{conversation_id}/events",
    ):
        response = client.get(path)
        assert response.status_code == 404
        assert response.json() == {"detail": "Conversation not found"}
    assert _conversation(client, other_body["csrf_token"], title="Other chat").status_code == 201
    session.expire_all()
    assert len(list_conversations(session, user_id=owner_id)) == 1
    assert len(list_messages(session, user_id=owner_id, conversation_id=conversation_id)) == 2
    assert len(list_events(session, user_id=owner_id, conversation_id=conversation_id)) == 2
    with pytest.raises(ConversationNotFoundError):
        list_messages(
            session, user_id=uuid.UUID(other_body["user_id"]), conversation_id=conversation_id
        )


def test_duplicate_event_and_message_sequences_are_rejected(client, session):
    body, _ = _demo_session(client)
    conversation = _conversation(client, body["csrf_token"]).json()
    conversation_id = uuid.UUID(conversation["id"])
    session.add(
        GenieConversationEvent(
            conversation_id=conversation_id,
            sequence=1,
            event_type="test",
            payload={},
        )
    )
    session.commit()
    session.add(
        GenieConversationEvent(
            conversation_id=conversation_id,
            sequence=1,
            event_type="duplicate",
            payload={},
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
    session.add(
        GenieMessage(
            conversation_id=conversation_id,
            sequence=1,
            role="user",
            content="hello",
        )
    )
    session.commit()
    session.add(
        GenieMessage(
            conversation_id=conversation_id,
            sequence=1,
            role="assistant",
            content="duplicate",
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_event_payload_sanitization_and_no_browser_event_append(client, session):
    body, _ = _demo_session(client)
    conversation = _conversation(client, body["csrf_token"]).json()
    conversation_id = uuid.UUID(conversation["id"])
    user_id = uuid.UUID(body["user_id"])
    for bad_payload in (
        {"token": "secret"},
        {"nested": {"confirmation_id": "secret"}},
        {"session_id": "secret"},
        {"authorization": "Bearer secret"},
        {"password": "secret"},
        {"data": {"csrf_token": "secret"}},
        {"ciphertext": "secret"},
    ):
        with pytest.raises(InvalidEventError):
            append_event(
                session,
                user_id=user_id,
                conversation_id=conversation_id,
                event_type="test",
                payload=bad_payload,
            )
    with pytest.raises(InvalidMessageError):
        append_message(
            session,
            user_id=user_id,
            conversation_id=conversation_id,
            role="system",
            content="   ",
        )
    # The browser has no route to fabricate events or messages.
    assert client.post(
        f"/api/genie/conversations/{conversation_id}/events",
        json={"event_type": "assistant", "payload": {}},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
    ).status_code in {404, 405}
    # A user_id in the create body is rejected rather than trusted.
    rejected = client.post(
        "/api/genie/conversations",
        json={"title": "x", "user_id": str(uuid.uuid4())},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
    )
    assert rejected.status_code == 422


def test_direct_service_session_creation_and_expiry_bounds(client, session):
    body, _ = _demo_session(client)
    session.expire_all()
    user = session.get(User, uuid.UUID(body["user_id"]))
    auth_token = session.scalar(select(AuthToken).where(AuthToken.user_id == user.id))
    created = create_genie_session(
        session,
        user_id=user.id,
        auth_token_id=auth_token.id,
        twiggy_token="direct-known-token",
        now=datetime(2030, 1, 1, tzinfo=UTC),
        ttl_hours=1,
    )
    assert decrypt_session_token(created.session) == "direct-known-token"
    assert created.session.expires_at.replace(tzinfo=UTC) == datetime(2030, 1, 1, 1, 0, tzinfo=UTC)
    assert created.raw_session_id != created.session.session_token_hash
    assert created.csrf_token != created.session.session_token_hash


def test_session_hash_uniqueness_and_sliding_activity_does_not_extend_expiry(client, session):
    _body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    expires_before = stored.expires_at
    created_before = stored.created_at
    stored.last_activity_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=30)
    session.commit()
    response = client.get("/api/genie/session")
    assert response.status_code == 200
    session.expire_all()
    stored = session.scalar(select(GenieSession).where(GenieSession.id == stored.id))
    assert stored.last_activity_at > stored.created_at
    assert stored.expires_at == expires_before

    duplicate = GenieSession(
        user_id=stored.user_id,
        auth_token_id=stored.auth_token_id,
        session_token_hash=stored.session_token_hash,
        token_nonce=stored.token_nonce,
        token_ciphertext=stored.token_ciphertext,
        csrf_token="different-csrf",
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1),
    )
    session.add(duplicate)
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
    assert created_before is not None


def test_logout_requires_valid_csrf_for_active_session(client, session):
    body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    missing = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver"},
    )
    assert missing.status_code == 403
    wrong = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": "wrong"},
    )
    assert wrong.status_code == 403
    session.expire_all()
    assert session.get(GenieSession, stored.id).revoked_at is None
    ok = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
    )
    assert ok.status_code == 204
    assert raw_cookie


def test_existing_eval_token_contract_unchanged_and_demo_matches_profile_validation(client):
    payload = {
        "diet": "eggetarian",
        "allergens": ["milk"],
        "city": "Bengaluru",
        "budget": 750,
    }
    rest_response = client.post("/api/eval/token", json=payload)
    assert rest_response.status_code == 200
    assert set(rest_response.json()) == {"token"}
    assert rest_response.json()["token"]

    invalid = client.post(
        "/api/genie/session/demo",
        json={**payload, "diet": "invalid-diet"},
        headers=ORIGIN_HEADERS,
    )
    assert invalid.status_code == 422
    valid = _demo(
        client,
        diet="eggetarian",
        allergens=["milk"],
        city="Bengaluru",
        budget=750,
    )
    assert valid.status_code == 200
    body = valid.json()
    assert body["diet"] == "eggetarian"
    assert body["allergens"] == ["dairy"]
    assert body["default_budget_paise"] == 75000


def test_demo_budget_accepts_rupee_boundaries_and_rejects_out_of_range(client):
    for rupees in (500, 450, 1, 92233720368547758):
        response = _demo(client, budget=rupees)
        assert response.status_code == 200, f"budget ₹{rupees} was rejected"
        assert response.json()["default_budget_paise"] == rupees * 100

    for payload in ({"budget": 0}, {"budget": 92233720368547759}, {"budget": None}):
        response = _demo(client, **payload)
        assert response.status_code == 422
    missing = dict(DEMO_PAYLOAD)
    missing.pop("budget")
    response = client.post("/api/genie/session/demo", json=missing, headers=ORIGIN_HEADERS)
    assert response.status_code == 422


def test_revoked_twiggy_token_rejects_current_session_but_logout_still_clears(client, session):
    body, raw_cookie = _demo_session(client)
    stored = session.scalar(select(GenieSession))
    auth_token = session.get(AuthToken, stored.auth_token_id)
    auth_token.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    session.commit()
    assert client.get("/api/genie/session").status_code == 401
    logout = client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
        cookies={GENIE_COOKIE_NAME: raw_cookie},
    )
    assert logout.status_code == 204
    session.expire_all()
    assert session.get(GenieSession, stored.id).revoked_at is not None
