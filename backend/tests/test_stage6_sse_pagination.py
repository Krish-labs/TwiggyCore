"""Regression tests for SSE replay pagination across event pages."""

from __future__ import annotations

import base64
import re
import uuid

import pytest

from backend.app.core.config import settings
from backend.app.services.genie_conversations import append_event
from backend.app.services.genie_turns import create_or_get_turn, finish_turn


@pytest.fixture(autouse=True)
def _genie_encryption_key(monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"g" * 32).decode()
    )


def _demo_session(client):
    demo = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    match = re.search(r"genie_session=([^;]+)", demo.headers["set-cookie"])
    assert match
    return demo, match.group(1)


def test_sse_replay_delivers_target_turn_events_beyond_the_first_page(client, session):
    demo, cookie = _demo_session(client)
    user_id = uuid.UUID(demo.json()["user_id"])
    conversation = client.post(
        "/api/genie/conversations",
        json={},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": demo.json()["csrf_token"]},
        cookies={"twiggy_genie_session": cookie},
    )
    assert conversation.status_code == 201, conversation.text
    conversation_id = uuid.UUID(conversation.json()["id"])

    turn, _ = create_or_get_turn(
        session,
        user_id=user_id,
        conversation_id=conversation_id,
        idempotency_key="sse-paginate",
        user_message="hi",
    )
    other_turn_id = uuid.uuid4()

    # 70 events of another turn, then 50 events of the target turn: the
    # target turn's events start beyond the first 100-event page.
    for index in range(70):
        append_event(
            session,
            user_id=user_id,
            conversation_id=conversation_id,
            event_type="tool.result",
            payload={"turn_id": str(other_turn_id), "n": index},
        )
    for index in range(50):
        append_event(
            session,
            user_id=user_id,
            conversation_id=conversation_id,
            event_type="tool.result",
            payload={"turn_id": str(turn.id), "n": index},
        )
    finish_turn(
        session,
        turn.id,
        status="COMPLETED",
        result={
            "conversation_id": str(conversation_id),
            "message": "done",
            "status": "completed",
            "error_code": None,
        },
    )

    headers = {
        "Origin": "http://testserver",
        "X-Genie-CSRF": demo.json()["csrf_token"],
        "Idempotency-Key": "sse-paginate",
    }
    response = client.post(
        f"/api/genie/conversations/{conversation_id}/messages/stream",
        json={"content": "hi"},
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert response.status_code == 200
    body = response.text
    target_ids = re.findall(r'"turn_id":"([^"]+)"', body)
    assert target_ids == [str(turn.id)] * 100
    assert str(other_turn_id) not in body
    assert len(re.findall(r"event: tool\.result", body)) == 50
