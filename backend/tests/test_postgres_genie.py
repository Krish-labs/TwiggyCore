import base64
import hashlib
import re
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.api.genie_security import GENIE_COOKIE_NAME
from backend.app.core.config import settings
from backend.app.models import AuthToken, GenieConversationEvent, GenieSession
from backend.app.services.genie_conversations import append_event, create_conversation
from backend.app.services.genie_crypto import TokenCipher, session_aad

TEST_GENIE_KEY = base64.b64encode(b"p" * 32).decode("ascii")
ORIGIN_HEADERS = {"Origin": "http://testserver", "X-Genie-Request": "1"}
DEMO_PAYLOAD = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}


@pytest.fixture(autouse=True)
def genie_postgres_settings(monkeypatch):
    monkeypatch.setattr(settings, "genie_token_encryption_key", TEST_GENIE_KEY)
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")
    monkeypatch.setattr(settings, "genie_session_ttl_hours", 24)
    monkeypatch.setattr(settings, "genie_session_idle_timeout_minutes", 120)
    monkeypatch.setattr(settings, "eval_rate_limit", 1000)
    monkeypatch.setattr(settings, "auth_rate_limit", 1000)


def _cookie_value(response) -> str | None:
    header = response.headers.get("set-cookie", "")
    match = re.search(rf"{GENIE_COOKIE_NAME}=([^;]*)", header)
    return match.group(1) if match else None


@pytest.mark.postgres
def test_postgres_genie_session_lifecycle_and_token_custody(postgres_client, postgres_session):
    demo = postgres_client.post(
        "/api/genie/session/demo", json=DEMO_PAYLOAD, headers=ORIGIN_HEADERS
    )
    assert demo.status_code == 200
    body = demo.json()
    raw_cookie = _cookie_value(demo)
    assert raw_cookie
    postgres_session.expire_all()
    stored = postgres_session.scalar(select(GenieSession))
    assert stored is not None
    assert stored.session_token_hash == hashlib.sha256(raw_cookie.encode()).hexdigest()
    assert raw_cookie not in stored.session_token_hash
    cipher = TokenCipher.from_setting(TEST_GENIE_KEY)
    plaintext = cipher.decrypt(
        bytes(stored.token_nonce),
        bytes(stored.token_ciphertext),
        aad=session_aad(stored.id, stored.user_id),
    )
    token = postgres_session.get(AuthToken, stored.auth_token_id)
    assert token is not None
    from backend.app.core.security import token_hash

    assert token_hash(plaintext) == token.token_hash

    current = postgres_client.get("/api/genie/session")
    assert current.status_code == 200
    assert current.json()["user_id"] == body["user_id"]

    created = postgres_client.post(
        "/api/genie/conversations",
        json={"title": "Postgres chat"},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
    )
    assert created.status_code == 201
    conversation_id = uuid.UUID(created.json()["id"])
    workspace = create_conversation(
        postgres_session,
        user_id=uuid.UUID(body["user_id"]),
        title="Extra",
    )
    assert workspace.id != conversation_id
    append_event(
        postgres_session,
        user_id=uuid.UUID(body["user_id"]),
        conversation_id=conversation_id,
        event_type="conversation.created",
        payload={"source": "postgres"},
    )

    logout = postgres_client.post(
        "/api/genie/session/logout",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": body["csrf_token"]},
    )
    assert logout.status_code == 204
    postgres_session.expire_all()
    assert postgres_session.get(GenieSession, stored.id).revoked_at is not None
    assert postgres_session.get(AuthToken, stored.auth_token_id).revoked_at is not None
    stale = postgres_client.get("/api/genie/session", cookies={GENIE_COOKIE_NAME: raw_cookie})
    assert stale.status_code == 401


@pytest.mark.postgres
def test_postgres_genie_conversation_isolation_and_sequence_constraint(
    postgres_client, postgres_session
):
    first = postgres_client.post(
        "/api/genie/session/demo", json=DEMO_PAYLOAD, headers=ORIGIN_HEADERS
    )
    assert first.status_code == 200
    first_body = first.json()
    first_user = uuid.UUID(first_body["user_id"])
    conversation = postgres_client.post(
        "/api/genie/conversations",
        json={"title": "Owner chat"},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": first_body["csrf_token"]},
    )
    assert conversation.status_code == 201
    conversation_id = uuid.UUID(conversation.json()["id"])

    postgres_client.cookies.clear()
    second = postgres_client.post(
        "/api/genie/session/demo", json=DEMO_PAYLOAD, headers=ORIGIN_HEADERS
    )
    assert second.status_code == 200
    assert second.json()["user_id"] != first_body["user_id"]
    for path in (
        f"/api/genie/conversations/{conversation_id}",
        f"/api/genie/conversations/{conversation_id}/messages",
        f"/api/genie/conversations/{conversation_id}/events",
    ):
        response = postgres_client.get(path)
        assert response.status_code == 404
        assert response.json() == {"detail": "Conversation not found"}

    with pytest.raises(IntegrityError) as failure:
        with postgres_session.begin_nested():
            postgres_session.add(
                GenieConversationEvent(
                    conversation_id=conversation_id,
                    sequence=1,
                    event_type="duplicate",
                    payload={},
                )
            )
            postgres_session.add(
                GenieConversationEvent(
                    conversation_id=conversation_id,
                    sequence=1,
                    event_type="duplicate-2",
                    payload={},
                )
            )
            postgres_session.flush()
    assert (
        failure.value.orig.diag.constraint_name
        == "uq_genie_conversation_events_conversation_sequence"
    )
    assert first_user != uuid.UUID(second.json()["user_id"])
