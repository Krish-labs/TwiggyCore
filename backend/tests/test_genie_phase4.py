from __future__ import annotations

import asyncio
import base64
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from backend.app.agents.providers import (
    ModelNotConfiguredError,
    ModelTurn,
    OpenAICompatibleModel,
    ScriptedModel,
)
from backend.app.agents.state import AgentToolCall
from backend.app.core.config import settings
from backend.app.models import GenieApprovalAudit, GeniePendingOrder, GenieToolExecution
from backend.app.services.genie_approvals import (
    PendingOrderConflict,
    PendingOrderNotFound,
    acknowledge_high_value,
    approve_pending_order,
    capture_preview,
    get_pending_order,
    reject_pending_order,
)
from backend.app.services.genie_conversations import create_conversation, list_events
from backend.app.services.genie_crypto import get_token_cipher
from backend.app.services.genie_mcp_client import MCPClientError, McpToolGateway, ToolCallOutcome
from backend.app.services.genie_turns import (
    TurnConflictError,
    begin_tool_execution,
    create_or_get_turn,
    finish_tool_execution,
    finish_turn,
    recover_interrupted_turn,
)
from backend.tests.commerce_helpers import add_dish, add_restaurant, add_user
from backend.tests.mcp_helpers import mcp_http_server


class PlacementGateway:
    def __init__(self, *, mcp_url, bearer_token, timeout_seconds, outcome=None):
        self.outcome = outcome or ToolCallOutcome(
            tool="place_order",
            ok=True,
            is_error=False,
            structured_content={"id": str(uuid.uuid4()), "status": "PLACED"},
        )
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return self.outcome


def preview_payload(total_paise: int, *, confirmation="raw-confirmation-must-not-leak"):
    now = datetime.now(UTC)
    return {
        "confirmation_id": confirmation,
        "cart_id": "cart-1",
        "expires_at": (now + timedelta(minutes=15)).isoformat(),
        "expires_in_seconds": 900,
        "delivery": {
            "city": "Pune",
            "address": "private address",
            "latitude": 18.5,
            "longitude": 73.8,
        },
        "restaurant": {"id": "R1", "name": "Cafe"},
        "items": [
            {
                "dish_id": "D1",
                "name": "Dish",
                "quantity": 1,
                "unit_price_paise": total_paise,
                "line_total_paise": total_paise,
            }
        ],
        "item_count": 1,
        "subtotal_paise": total_paise,
        "total_paise": total_paise,
        "eta_minutes": 20,
    }


def create_pending(
    db,
    user_id,
    conversation_id,
    turn_id,
    total_paise,
    *,
    confirmation="raw-confirmation-must-not-leak",
):
    result = capture_preview(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        turn_id=turn_id,
        structured_content=preview_payload(total_paise, confirmation=confirmation),
    )
    assert "raw-confirmation-must-not-leak" not in str(result)
    return uuid.UUID(result["pending_order_id"]), result


def test_turn_idempotency_replays_same_turn_and_rejects_changed_request(session):
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, created = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="same-request",
        user_message="show menu",
    )
    duplicate, created_again = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="same-request",
        user_message="show menu",
    )
    assert created and not created_again and duplicate.id == turn.id
    with pytest.raises(TurnConflictError):
        create_or_get_turn(
            session,
            user_id=user.user_id,
            conversation_id=conversation.id,
            idempotency_key="same-request",
            user_message="add something",
        )


def test_tool_intent_is_durable_and_safe_outcome_contains_no_arguments(session):
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="tool-record",
        user_message="add dish",
    )
    call = begin_tool_execution(
        session, turn_id=turn.id, call_key="a" * 64, tool_name="add_to_cart"
    )
    finish_tool_execution(
        session,
        turn_id=turn.id,
        call_key="a" * 64,
        status="SUCCEEDED",
        safe_result={"ok": True},
    )
    session.refresh(call)
    assert call.status == "SUCCEEDED"
    assert call.safe_result == {"ok": True}


def test_preview_confirmation_is_encrypted_and_summary_is_safe(session, monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"a" * 32).decode()
    )
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="preview",
        user_message="preview cart",
    )
    pending_id, safe = create_pending(session, user.user_id, conversation.id, turn.id, 199_900)
    row = session.get(GeniePendingOrder, pending_id)
    assert row is not None
    assert row.confirmation_ciphertext != b"raw-confirmation-must-not-leak"
    assert b"raw-confirmation-must-not-leak" not in row.confirmation_ciphertext
    assert "address" not in safe
    assert "raw-confirmation-must-not-leak" not in str(row.preview_summary)
    confirmation = get_token_cipher().decrypt(
        row.confirmation_nonce,
        row.confirmation_ciphertext,
        aad=f"genie-pending-order:{row.id}:{row.user_id}:{row.conversation_id}".encode(),
    )
    assert confirmation == "raw-confirmation-must-not-leak"


@pytest.mark.parametrize("total", [199_900, 200_000])
def test_low_value_explicit_approval_places_once(session, monkeypatch, total):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"b" * 32).decode()
    )
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key=f"low-{total}",
        user_message="preview cart",
    )
    pending_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, total)
    gateway = PlacementGateway(mcp_url="http://mcp", bearer_token="secret", timeout_seconds=5)
    result = asyncio.run(
        approve_pending_order(
            session,
            user_id=user.user_id,
            pending_order_id=pending_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert result["status"] == "PLACED"
    assert len(gateway.calls) == 1
    assert gateway.calls[0][0] == "place_order"
    assert gateway.calls[0][1]["acknowledge_high_value"] is False
    replay = asyncio.run(
        approve_pending_order(
            session,
            user_id=user.user_id,
            pending_order_id=pending_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert replay["status"] == "PLACED"
    assert len(gateway.calls) == 1


def test_high_value_requires_separate_acknowledgement(session, monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"c" * 32).decode()
    )
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="high-value",
        user_message="preview cart",
    )
    pending_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 200_100)
    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            acknowledge_high_value(
                session,
                user_id=user.user_id,
                pending_order_id=pending_id,
                bearer_token="secret",
                gateway_factory=lambda **kwargs: PlacementGateway(**kwargs),
            )
        )
    gateway = PlacementGateway(mcp_url="http://mcp", bearer_token="secret", timeout_seconds=5)
    approval = asyncio.run(
        approve_pending_order(
            session,
            user_id=user.user_id,
            pending_order_id=pending_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert approval["status"] == "AWAITING_HIGH_VALUE_ACK"
    assert gateway.calls == []
    placed = asyncio.run(
        acknowledge_high_value(
            session,
            user_id=user.user_id,
            pending_order_id=pending_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert placed["status"] == "PLACED"
    assert gateway.calls[0][1]["acknowledge_high_value"] is True


def test_rejection_and_cross_user_access_fail_closed(session, monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"d" * 32).decode()
    )
    owner = add_user(session)
    other = add_user(session)
    conversation = create_conversation(session, user_id=owner.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=owner.user_id,
        conversation_id=conversation.id,
        idempotency_key="reject",
        user_message="preview cart",
    )
    pending_id, _ = create_pending(session, owner.user_id, conversation.id, turn.id, 100_000)
    with pytest.raises(PendingOrderNotFound):
        get_pending_order(session, user_id=other.user_id, pending_order_id=pending_id)
    rejected = reject_pending_order(session, user_id=owner.user_id, pending_order_id=pending_id)
    assert rejected["status"] == "REJECTED"
    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            approve_pending_order(
                session,
                user_id=owner.user_id,
                pending_order_id=pending_id,
                bearer_token="unused",
            )
        )


def test_turn_completion_is_idempotent(session):
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="finish",
        user_message="hello",
    )
    finish_turn(session, turn.id, status="COMPLETED", result={"message": "ok"})
    finish_turn(session, turn.id, status="FAILED", result={"message": "bad"})
    session.refresh(turn)
    assert turn.status == "COMPLETED"
    assert turn.result == {"message": "ok"}


def test_stale_turn_marks_mutation_unknown_and_persists_safe_error(session):
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="stale-mutation",
        user_message="add item",
    )
    begin_tool_execution(session, turn_id=turn.id, call_key="b" * 64, tool_name="add_to_cart")
    turn.updated_at = datetime.now(UTC) - timedelta(minutes=11)
    session.commit()
    assert recover_interrupted_turn(session, turn)
    session.refresh(turn)
    execution = session.scalar(
        select(GenieToolExecution).where(GenieToolExecution.turn_id == turn.id)
    )
    events = list_events(session, user_id=user.user_id, conversation_id=conversation.id)
    assert turn.status == "OUTCOME_UNKNOWN"
    assert execution.status == "OUTCOME_UNKNOWN"
    assert events[-1].event_type == "error"
    assert events[-1].payload["code"] == "OUTCOME_UNKNOWN"


def test_sse_stream_persists_deltas_and_idempotent_retry_does_not_rerun(
    client, session, monkeypatch
):
    from backend.app.services import genie_agent
    from backend.tests.test_genie_agent import tool_defs

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"e" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")
    calls = []

    class EmptyGateway:
        tools = tool_defs()

        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call_tool(self, name, arguments):
            assert name == "preview_order"
            assert arguments == {}
            return ToolCallOutcome(
                tool=name,
                ok=True,
                is_error=False,
                structured_content=preview_payload(
                    12_500, confirmation="raw-confirmation-must-not-leak"
                ),
            )

    def make_model():
        calls.append("model")
        return ScriptedModel(
            [
                ModelTurn(
                    tool_calls=[AgentToolCall(id="preview-1", name="preview_order", arguments={})]
                ),
                ModelTurn(content="Hello world"),
            ],
            stream_chunks=["Hello ", "world"],
        )

    monkeypatch.setattr(genie_agent, "get_model_provider", make_model)
    monkeypatch.setattr(genie_agent, "McpToolGateway", EmptyGateway)
    session_response = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    cookie = session_response.cookies.get("twiggy_genie_session")
    csrf = session_response.json()["csrf_token"]
    conversation = client.post(
        "/api/genie/conversations",
        json={},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    ).json()["id"]
    headers = {
        "Origin": "http://testserver",
        "X-Genie-CSRF": csrf,
        "Idempotency-Key": "sse-turn-1",
    }
    response = client.post(
        f"/api/genie/conversations/{conversation}/messages/stream",
        json={"content": "hello"},
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert "event: assistant_delta" in response.text
    assert '"delta":"Hello "' in response.text
    assert '"delta":"world"' in response.text
    assert "event: assistant_completed" in response.text
    assert "event: order_preview" in response.text
    assert "event: approval_required" in response.text
    assert "raw-confirmation-must-not-leak" not in response.text
    event_ids = [
        line.split(":", 1)[1].strip()
        for line in response.text.splitlines()
        if line.startswith("id:")
    ]
    assert len(event_ids) == len(set(event_ids))
    sequences = [int(event_id.rsplit(":", 1)[1]) for event_id in event_ids]
    assert sequences == sorted(sequences)

    pending_rows = session.scalars(select(GeniePendingOrder)).all()
    assert len(pending_rows) == 1
    assert b"raw-confirmation-must-not-leak" not in pending_rows[0].confirmation_ciphertext
    assert "raw-confirmation-must-not-leak" not in str(pending_rows[0].preview_summary)

    replay = client.post(
        f"/api/genie/conversations/{conversation}/messages/stream",
        json={"content": "hello"},
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert replay.status_code == 200
    assert "Hello world" in replay.text
    assert calls == ["model"]
    resumed = client.post(
        f"/api/genie/conversations/{conversation}/messages/stream",
        json={"content": "hello"},
        headers={**headers, "Last-Event-ID": event_ids[-1]},
        cookies={"twiggy_genie_session": cookie},
    )
    assert resumed.status_code == 200
    assert resumed.text == ""
    assert calls == ["model"]


def test_unconfigured_provider_is_a_typed_sse_error_not_an_assistant_reply(client, monkeypatch):
    from backend.app.services import genie_agent

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"u" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")

    def fail_unconfigured():
        raise ModelNotConfiguredError()

    monkeypatch.setattr(genie_agent, "get_model_provider", fail_unconfigured)
    demo = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    cookie = demo.cookies.get("twiggy_genie_session")
    csrf = demo.json()["csrf_token"]
    conversation = client.post(
        "/api/genie/conversations",
        json={},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    ).json()["id"]
    response = client.post(
        f"/api/genie/conversations/{conversation}/messages/stream",
        json={"content": "Find restaurants"},
        headers={
            "Origin": "http://testserver",
            "X-Genie-CSRF": csrf,
            "Idempotency-Key": "model-not-configured",
        },
        cookies={"twiggy_genie_session": cookie},
    )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "MODEL_PROVIDER_NOT_CONFIGURED"
    assert "GENIE_LLM_API_KEY" in response.json()["detail"]["message"]
    messages = client.get(
        f"/api/genie/conversations/{conversation}/messages",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    )
    assert messages.status_code == 200
    assert messages.json() == []


def test_provider_preflight_allows_retry_with_same_key_after_configuration(client, monkeypatch):
    from uuid import UUID

    from backend.app.agents.providers import ModelNotConfiguredError
    from backend.app.services import genie_agent
    from backend.app.services.genie_conversations import append_message

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"q" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")
    demo = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    cookie = demo.cookies.get("twiggy_genie_session")
    csrf = demo.json()["csrf_token"]
    conversation = client.post(
        "/api/genie/conversations",
        json={},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    ).json()["id"]
    headers = {
        "Origin": "http://testserver",
        "X-Genie-CSRF": csrf,
        "Idempotency-Key": "provider-recovery-same-key",
    }

    def unavailable():
        raise ModelNotConfiguredError()

    monkeypatch.setattr(genie_agent, "get_model_provider", unavailable)
    first = client.post(
        f"/api/genie/conversations/{conversation}/messages",
        json={"content": "Show me my cart"},
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert first.status_code == 503
    assert first.json()["detail"]["code"] == "MODEL_PROVIDER_NOT_CONFIGURED"

    monkeypatch.setattr(genie_agent, "get_model_provider", lambda: object())

    async def completed_turn(db, *, raw_session_id, conversation_id, user_message, **kwargs):
        append_message(
            db,
            user_id=UUID(demo.json()["user_id"]),
            conversation_id=conversation_id,
            role="user",
            content=user_message,
        )
        return genie_agent.GenieTurnResult(
            conversation_id=str(conversation_id), message="Cart is empty.", status="completed"
        )

    from backend.app.api import genie as genie_api

    monkeypatch.setattr(genie_api, "run_genie_turn", completed_turn)
    retry = client.post(
        f"/api/genie/conversations/{conversation}/messages",
        json={"content": "Show me my cart"},
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert retry.status_code == 200
    assert retry.json()["message"] == "Cart is empty."
    messages = client.get(
        f"/api/genie/conversations/{conversation}/messages",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    )
    assert [row["content"] for row in messages.json()] == ["Show me my cart"]


def test_sse_catalog_and_cart_events_include_only_sanitized_backend_results(
    client, session, monkeypatch
):
    from backend.app.services import genie_agent
    from backend.tests.test_genie_agent import tool_defs

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"f" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")

    class CatalogGateway:
        tools = tool_defs()

        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call_tool(self, name, arguments):
            expected_arguments = {
                "search_restaurants": {"cuisine": "south"},
                "get_menu": {"restaurant_id": "R1"},
                "add_to_cart": {"dish_id": "D1", "quantity": 2},
            }
            assert arguments == expected_arguments[name]
            if name == "search_restaurants":
                data = {
                    "city": "Pune",
                    "count": 1,
                    "address": "private address sentinel",
                    "confirmation_id": "raw-confirmation-sentinel",
                    "results": [
                        {
                            "id": "R1",
                            "name": "Cafe",
                            "cuisine": "South Indian",
                            "rating": 4.6,
                            "distance_km": 1.2,
                            "eta_minutes": 25,
                            "accepting_orders": True,
                        }
                    ],
                }
            elif name == "get_menu":
                data = {
                    "restaurant": {"id": "R1", "name": "Cafe"},
                    "dishes": [
                        {
                            "id": "D1",
                            "name": "Masala dosa",
                            "price_paise": 15000,
                            "rating": 4.5,
                        }
                    ],
                }
            else:
                data = {
                    "cart_id": "C1",
                    "restaurant": {"id": "R1", "name": "Cafe"},
                    "items": [
                        {
                            "dish_id": "D1",
                            "name": "Masala dosa",
                            "quantity": 2,
                            "unit_price_paise": 15000,
                            "line_total_paise": 30000,
                        }
                    ],
                    "item_count": 2,
                    "total_paise": 30000,
                }
            return ToolCallOutcome(tool=name, ok=True, is_error=False, structured_content=data)

    monkeypatch.setattr(
        genie_agent,
        "get_model_provider",
        lambda: ScriptedModel(
            [
                ModelTurn(
                    tool_calls=[
                        AgentToolCall(
                            id="search", name="search_restaurants", arguments={"cuisine": "south"}
                        )
                    ]
                ),
                ModelTurn(
                    tool_calls=[
                        AgentToolCall(
                            id="menu",
                            name="get_menu",
                            arguments={"restaurant_id": "R1"},
                        )
                    ]
                ),
                ModelTurn(
                    tool_calls=[
                        AgentToolCall(
                            id="cart",
                            name="add_to_cart",
                            arguments={"dish_id": "D1", "quantity": 2},
                        )
                    ]
                ),
                ModelTurn(content="I found a place and added the dish you asked for."),
            ]
        ),
    )
    monkeypatch.setattr(genie_agent, "McpToolGateway", CatalogGateway)
    demo = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    cookie = demo.cookies.get("twiggy_genie_session")
    csrf = demo.json()["csrf_token"]
    conversation = client.post(
        "/api/genie/conversations",
        json={},
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    ).json()["id"]
    response = client.post(
        f"/api/genie/conversations/{conversation}/messages/stream",
        json={"content": "Find a South Indian place and add two dosas"},
        headers={
            "Origin": "http://testserver",
            "X-Genie-CSRF": csrf,
            "Idempotency-Key": "catalog-cart-results",
        },
        cookies={"twiggy_genie_session": cookie},
    )
    assert response.status_code == 200
    assert '"tool":"search_restaurants"' in response.text
    assert '"name":"Cafe"' in response.text
    assert '"tool":"add_to_cart"' in response.text
    assert '"name":"Masala dosa"' in response.text
    assert "cart_updated" in response.text
    assert "private address sentinel" not in response.text
    assert "raw-confirmation-sentinel" not in response.text


def test_browser_approval_requires_csrf_and_separate_high_value_ack(client, session, monkeypatch):
    from backend.app.services import genie_approvals

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"f" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")
    created_gateways = []

    def gateway_factory(**kwargs):
        gateway = PlacementGateway(**kwargs)
        created_gateways.append(gateway)
        return gateway

    monkeypatch.setattr(genie_approvals, "McpToolGateway", gateway_factory)
    session_response = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    cookie = session_response.cookies.get("twiggy_genie_session")
    csrf = session_response.json()["csrf_token"]
    user_id = uuid.UUID(session_response.json()["user_id"])
    conversation_id = uuid.UUID(
        client.post(
            "/api/genie/conversations",
            json={},
            headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
            cookies={"twiggy_genie_session": cookie},
        ).json()["id"]
    )
    turn, _ = create_or_get_turn(
        session,
        user_id=user_id,
        conversation_id=conversation_id,
        idempotency_key="approval-turn",
        user_message="preview cart",
    )
    pending_id, _ = create_pending(session, user_id, conversation_id, turn.id, 200_100)
    path = f"/api/genie/pending-orders/{pending_id}"
    get_denied = client.get(path, cookies={"twiggy_genie_session": cookie})
    assert get_denied.status_code == 403
    safe_pending = client.get(
        path,
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    )
    assert safe_pending.status_code == 200
    assert safe_pending.json()["status"] == "PENDING_APPROVAL"
    assert created_gateways == []  # Preview retrieval never places an order.
    same_origin_get = client.get(
        path,
        headers={"Referer": "http://testserver/app", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    )
    assert same_origin_get.status_code == 200
    foreign_referer_get = client.get(
        path,
        headers={"Referer": "https://attacker.example/app", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    )
    assert foreign_referer_get.status_code == 403
    denied = client.post(
        f"{path}/approve",
        headers={"Origin": "http://testserver"},
        cookies={"twiggy_genie_session": cookie},
    )
    assert denied.status_code == 403

    headers = {"Origin": "http://testserver", "X-Genie-CSRF": csrf}
    approval = client.post(
        f"{path}/approve", headers=headers, cookies={"twiggy_genie_session": cookie}
    )
    assert approval.status_code == 200
    assert approval.json()["status"] == "AWAITING_HIGH_VALUE_ACK"
    assert created_gateways == []

    ack = client.post(
        f"{path}/acknowledge-high-value",
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert ack.status_code == 200
    assert ack.json()["status"] == "PLACED"
    assert created_gateways[0].calls[0][1]["acknowledge_high_value"] is True
    assert "raw-confirmation-must-not-leak" not in ack.text
    events = client.get(
        f"/api/genie/conversations/{conversation_id}/events",
        headers={"Origin": "http://testserver"},
        cookies={"twiggy_genie_session": cookie},
    )
    assert events.status_code == 200
    assert [event["event_type"] for event in events.json()] == [
        "high_value_ack_required",
        "order_placed",
    ]
    audit_rows = session.scalars(
        select(GenieApprovalAudit)
        .where(GenieApprovalAudit.pending_order_id == pending_id)
        .order_by(GenieApprovalAudit.created_at)
    ).all()
    assert [(row.action, row.outcome) for row in audit_rows] == [
        ("APPROVE", "ACKNOWLEDGEMENT_REQUIRED"),
        ("HIGH_VALUE_ACK", "PLACED"),
    ]
    assert all(row.user_id == user_id for row in audit_rows)
    assert all(row.conversation_id == conversation_id for row in audit_rows)
    assert all(row.turn_id == turn.id for row in audit_rows)
    assert len({row.request_id for row in audit_rows}) == 2
    assert "raw-confirmation-must-not-leak" not in str(audit_rows)

    repeated_ack = client.post(
        f"{path}/acknowledge-high-value", headers=headers, cookies={"twiggy_genie_session": cookie}
    )
    assert repeated_ack.status_code == 200
    assert repeated_ack.json()["status"] == "PLACED"
    assert len(created_gateways) == 1
    assert len(created_gateways) == 1
    repeated_audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == pending_id,
            GenieApprovalAudit.action == "HIGH_VALUE_ACK",
            GenieApprovalAudit.outcome == "DUPLICATE",
        )
    )
    assert repeated_audit is not None

    expired_turn, _ = create_or_get_turn(
        session,
        user_id=user_id,
        conversation_id=conversation_id,
        idempotency_key="expired-approval-audit",
        user_message="preview again",
    )
    expired_id, _ = create_pending(
        session,
        user_id,
        conversation_id,
        expired_turn.id,
        10_000,
        confirmation="expired-audit-confirmation",
    )
    expired_row = session.get(GeniePendingOrder, expired_id)
    expired_row.created_at = datetime.now(UTC) - timedelta(hours=1)
    expired_row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    expired_response = client.post(
        f"/api/genie/pending-orders/{expired_id}/approve",
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert expired_response.status_code == 409
    expired_audit = session.scalar(
        select(GenieApprovalAudit).where(GenieApprovalAudit.pending_order_id == expired_id)
    )
    assert expired_audit is not None
    assert expired_audit.action == "APPROVE"
    assert expired_audit.outcome == "EXPIRED"
    assert len(created_gateways) == 1

    failed_turn, _ = create_or_get_turn(
        session,
        user_id=user_id,
        conversation_id=conversation_id,
        idempotency_key="failed-approval-audit",
        user_message="preview once more",
    )
    failed_id, _ = create_pending(
        session,
        user_id,
        conversation_id,
        failed_turn.id,
        15_000,
        confirmation="failed-audit-confirmation",
    )

    class RejectedGateway(PlacementGateway):
        def __init__(self, **kwargs):
            super().__init__(
                **kwargs,
                outcome=ToolCallOutcome(
                    tool="place_order",
                    ok=False,
                    is_error=True,
                    error_code="PLACE_ORDER_REJECTED",
                ),
            )

    monkeypatch.setattr(
        genie_approvals,
        "McpToolGateway",
        lambda **kwargs: RejectedGateway(**kwargs),
    )
    failed_response = client.post(
        f"/api/genie/pending-orders/{failed_id}/approve",
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert failed_response.status_code == 409
    failed_audit = session.scalar(
        select(GenieApprovalAudit).where(GenieApprovalAudit.pending_order_id == failed_id)
    )
    assert failed_audit is not None
    assert failed_audit.action == "APPROVE"
    assert failed_audit.outcome == "PLACEMENT_FAILED"
    assert session.get(GeniePendingOrder, failed_id).status == "FAILED"
    assert "failed-audit-confirmation" not in str(failed_audit)


def create_browser_pending_order(client, session, monkeypatch, *, total_paise, key):
    from backend.app.services import genie_approvals

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"z" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")
    monkeypatch.setattr(
        genie_approvals, "McpToolGateway", lambda **kwargs: PlacementGateway(**kwargs)
    )
    session_response = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    assert session_response.status_code == 200
    cookie = session_response.cookies.get("twiggy_genie_session")
    csrf = session_response.json()["csrf_token"]
    user_id = uuid.UUID(session_response.json()["user_id"])
    headers = {"Origin": "http://testserver", "X-Genie-CSRF": csrf}
    conversation_response = client.post(
        "/api/genie/conversations",
        json={},
        headers=headers,
        cookies={"twiggy_genie_session": cookie},
    )
    assert conversation_response.status_code == 201
    conversation_id = uuid.UUID(conversation_response.json()["id"])
    turn, _ = create_or_get_turn(
        session,
        user_id=user_id,
        conversation_id=conversation_id,
        idempotency_key=key,
        user_message="preview cart",
    )
    pending_id, _ = create_pending(
        session,
        user_id,
        conversation_id,
        turn.id,
        total_paise,
        confirmation=f"{key}-confirmation-secret",
    )
    return {
        "cookie": cookie,
        "headers": headers,
        "user_id": user_id,
        "conversation_id": conversation_id,
        "turn_id": turn.id,
        "pending_id": pending_id,
    }


def test_openai_compatible_provider_emits_actual_sse_content_deltas():
    captured = {}

    def respond(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            content=(
                'data: {"choices":[{"delta":{"content":"Live "}}]}\n\n'
                'data: {"choices":[{"delta":{"content":"tokens"}}]}\n\n'
                "data: [DONE]\n\n"
            ),
            headers={"content-type": "text/event-stream"},
        )

    model = OpenAICompatibleModel(
        base_url="https://provider.test/v1",
        api_key="local-test-key",
        model_name="test-model",
        transport=httpx.MockTransport(respond),
    )

    async def collect():
        deltas = []
        final = None
        async for event in model.generate_stream(messages=[], tools=[]):
            if event.delta:
                deltas.append(event.delta)
            if event.turn:
                final = event.turn
        return deltas, final

    deltas, final = asyncio.run(collect())
    assert deltas == ["Live ", "tokens"]
    assert final.content == "Live tokens"
    assert captured["body"]["stream"] is True


def test_expired_preview_is_terminal_and_encrypted_confirmation_is_unusable(session, monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"h" * 32).decode()
    )
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="expired-preview",
        user_message="preview cart",
    )
    pending_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 100_000)
    row = session.get(GeniePendingOrder, pending_id)
    row.created_at = datetime.now(UTC) - timedelta(hours=1)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    with pytest.raises(PendingOrderConflict):
        reject_pending_order(session, user_id=user.user_id, pending_order_id=pending_id)
    session.refresh(row)
    assert row.status == "EXPIRED"

    row.status = "PENDING_APPROVAL"
    row.expires_at = datetime.now(UTC) + timedelta(minutes=10)
    row.confirmation_ciphertext = b"tampered"
    session.commit()
    gateway_calls = []

    def gateway_factory(**kwargs):
        gateway_calls.append(kwargs)
        return PlacementGateway(**kwargs)

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"i" * 32).decode()
    )
    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            approve_pending_order(
                session,
                user_id=user.user_id,
                pending_order_id=pending_id,
                bearer_token="secret",
                gateway_factory=gateway_factory,
            )
        )
    assert gateway_calls == []
    session.refresh(row)
    assert row.status == "FAILED"
    assert row.last_error_code == "CONFIRMATION_DECRYPTION_FAILED"


def test_ambiguous_placement_is_recorded_and_never_retried(session, monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"j" * 32).decode()
    )
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="unknown-place",
        user_message="preview cart",
    )
    pending_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 100_000)
    calls = []

    class UnknownGateway(PlacementGateway):
        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            raise MCPClientError(code="MCP_UNAVAILABLE", outcome_unknown=True)

    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            approve_pending_order(
                session,
                user_id=user.user_id,
                pending_order_id=pending_id,
                bearer_token="secret",
                gateway_factory=lambda **kwargs: UnknownGateway(**kwargs),
            )
        )
    row = session.get(GeniePendingOrder, pending_id)
    assert row.status == "OUTCOME_UNKNOWN"
    execution = session.scalar(
        select(GenieToolExecution).where(GenieToolExecution.turn_id == turn.id)
    )
    assert execution.status == "OUTCOME_UNKNOWN"
    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            approve_pending_order(
                session,
                user_id=user.user_id,
                pending_order_id=pending_id,
                bearer_token="secret",
                gateway_factory=lambda **kwargs: UnknownGateway(**kwargs),
            )
        )
    assert len(calls) == 1


def test_official_mcp_preview_capture_and_approved_placement(engine, session, monkeypatch):
    from sqlalchemy import func
    from sqlalchemy.orm import sessionmaker

    from backend.app.models import Order
    from backend.app.services.carts import add_cart_item

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"l" * 32).decode()
    )
    user = add_user(session, city="Bengaluru", diet="veg", budget_paise=500_000)
    add_restaurant(session, "R_PHASE4", city="Bengaluru", is_open=True, open_hours="00:00-23:59")
    add_dish(session, "D_PHASE4", "R_PHASE4", veg_type="veg", price_paise=12_500)
    add_cart_item(session, user.user_id, "D_PHASE4", quantity=1)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="real-mcp-approval",
        user_message="preview then approve",
    )
    with mcp_http_server(sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)) as url:

        async def preview():
            async with McpToolGateway(mcp_url=f"{url}/mcp", bearer_token=user.token) as gateway:
                return await gateway.call_tool("preview_order", {})

        outcome = asyncio.run(preview())
        assert outcome.ok
        pending = capture_preview(
            session,
            user_id=user.user_id,
            conversation_id=conversation.id,
            turn_id=turn.id,
            structured_content=outcome.structured_content,
        )
        assert pending["total_paise"] == 12_500
        pending_id = uuid.UUID(pending["pending_order_id"])
        result = asyncio.run(
            approve_pending_order(
                session,
                user_id=user.user_id,
                pending_order_id=pending_id,
                bearer_token=user.token,
                mcp_url=f"{url}/mcp",
            )
        )
    assert result["status"] == "PLACED"
    assert session.scalar(select(func.count()).select_from(Order)) == 1


def test_genie_cart_refresh_uses_protected_official_mcp_view_cart(client, monkeypatch):
    from backend.app.api import genie as genie_api

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"r" * 32).decode()
    )
    monkeypatch.setattr(settings, "genie_cookie_secure", False)
    monkeypatch.setattr(settings, "genie_allowed_origins", "http://testserver")
    monkeypatch.setattr(settings, "genie_mcp_url", "http://mcp.test/mcp")
    calls = []
    received_tokens = []
    cart_view = {
        "cart_id": "cart-1",
        "restaurant": {"id": "R1", "name": "Masala Kitchen 17"},
        "items": [{"dish_id": "D1", "name": "Kadai Paneer (Special)", "quantity": 1}],
        "item_count": 1,
        "subtotal_paise": 22800,
        "total_paise": 22800,
        "eta_minutes": 25,
        "budget_paise": 50000,
    }

    class ReadOnlyCartGateway:
        def __init__(self, *, mcp_url, bearer_token, timeout_seconds):
            assert mcp_url == "http://mcp.test/mcp"
            received_tokens.append(bearer_token)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            return ToolCallOutcome(tool=name, ok=True, is_error=False, structured_content=cart_view)

    monkeypatch.setattr(genie_api, "McpToolGateway", ReadOnlyCartGateway)
    demo = client.post(
        "/api/genie/session/demo",
        json={"diet": "veg", "allergens": [], "city": "Pune", "budget": 500},
        headers={"Origin": "http://testserver", "X-Genie-Request": "1"},
    )
    cookie = demo.cookies.get("twiggy_genie_session")
    csrf = demo.json()["csrf_token"]

    response = client.get(
        "/api/genie/cart",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
        cookies={"twiggy_genie_session": cookie},
    )
    assert response.status_code == 200
    assert response.json() == cart_view
    assert calls == [("view_cart", {})]
    assert len(received_tokens) == 1 and received_tokens[0]
    assert received_tokens[0] not in response.text

    missing_csrf = client.get(
        "/api/genie/cart",
        headers={"Origin": "http://testserver"},
        cookies={"twiggy_genie_session": cookie},
    )
    assert missing_csrf.status_code == 403

    client.cookies.clear()
    missing_session = client.get(
        "/api/genie/cart",
        headers={"Origin": "http://testserver", "X-Genie-CSRF": csrf},
    )
    assert missing_session.status_code == 401


def test_approval_failure_finalizes_and_correlates_unexpected_token_decryption(
    client, session, monkeypatch, caplog
):
    from backend.app.api import genie as genie_api
    from backend.app.models import GenieApprovalAudit

    caplog.set_level("INFO")
    original_session_token_lookup = genie_api._mcp_token_for_session
    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="decrypt-error"
    )
    monkeypatch.setattr(
        genie_api,
        "_mcp_token_for_session",
        lambda *_args: (_ for _ in ()).throw(
            RuntimeError("raw-token-sentinel raw-confirmation-sentinel")
        ),
    )
    headers = {**context["headers"], "X-Request-ID": "caller-controlled-id"}
    response = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/approve",
        headers=headers,
        cookies={"twiggy_genie_session": context["cookie"]},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Approval could not be completed"
    request_id = uuid.UUID(response.headers["X-Request-ID"])
    audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == context["pending_id"]
        )
    )
    assert audit.request_id == request_id
    assert audit.outcome == "ACTION_FAILED"
    assert str(request_id) != "caller-controlled-id"
    assert any(
        getattr(record, "request_id", None) == str(request_id)
        and getattr(record, "action", None) == "APPROVE"
        and getattr(record, "outcome", None) == "ACTION_FAILED"
        for record in caplog.records
    )
    assert "caller-controlled-id" not in response.headers["X-Request-ID"]
    assert "raw-token-sentinel" not in response.text + caplog.text + str(audit)
    assert "raw-confirmation-sentinel" not in response.text + caplog.text + str(audit)
    assert f"{context['pending_id']}-confirmation-secret" not in response.text + caplog.text + str(
        audit
    )

    from backend.app.services import genie_approvals

    monkeypatch.setattr(genie_api, "_mcp_token_for_session", original_session_token_lookup)
    confirmation_context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="confirmation-decrypt-error"
    )
    monkeypatch.setattr(
        genie_approvals,
        "_decrypt_confirmation",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("raw-confirmation-decryption-sentinel")),
    )
    confirmation_response = client.post(
        f"/api/genie/pending-orders/{confirmation_context['pending_id']}/approve",
        headers=confirmation_context["headers"],
        cookies={"twiggy_genie_session": confirmation_context["cookie"]},
    )
    confirmation_audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == confirmation_context["pending_id"]
        )
    )
    assert confirmation_response.status_code == 500
    assert confirmation_audit.outcome == "PLACEMENT_FAILED", (
        confirmation_audit.outcome,
        session.get(GeniePendingOrder, confirmation_context["pending_id"]).status,
    )
    assert session.get(GeniePendingOrder, confirmation_context["pending_id"]).status == "FAILED"
    assert "raw-confirmation-decryption-sentinel" not in confirmation_response.text


def test_unexpected_approval_service_exception_is_audited_safely(client, session, monkeypatch):
    from backend.app.api import genie as genie_api
    from backend.app.models import GenieApprovalAudit

    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="service-error"
    )
    monkeypatch.setattr(
        genie_api,
        "approve_pending_order",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("private failure detail")),
    )
    response = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/approve",
        headers=context["headers"],
        cookies={"twiggy_genie_session": context["cookie"]},
    )
    audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == context["pending_id"]
        )
    )

    assert response.status_code == 500
    assert audit.outcome == "ACTION_FAILED"
    assert "private failure detail" not in response.text

    from sqlalchemy.exc import OperationalError

    uncertain = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="service-db-error"
    )

    def fail_after_placement_claim(db, *, user_id, pending_order_id, **_kwargs):
        pending = db.get(GeniePendingOrder, pending_order_id)
        pending.status = "PLACING"
        db.commit()
        raise OperationalError("place_order", {}, RuntimeError("database disconnected"))

    monkeypatch.setattr(genie_api, "approve_pending_order", fail_after_placement_claim)
    uncertain_response = client.post(
        f"/api/genie/pending-orders/{uncertain['pending_id']}/approve",
        headers=uncertain["headers"],
        cookies={"twiggy_genie_session": uncertain["cookie"]},
    )
    uncertain_audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == uncertain["pending_id"]
        )
    )
    assert uncertain_response.status_code == 409
    assert uncertain_response.json()["detail"] == "Order placement outcome is unknown"
    assert uncertain_audit.outcome == "OUTCOME_UNKNOWN"
    assert session.get(GeniePendingOrder, uncertain["pending_id"]).status == "PLACING"


def test_mcp_connection_failure_and_unknown_outcome_have_distinct_audits(
    client, session, monkeypatch
):
    from backend.app.models import GenieApprovalAudit
    from backend.app.services import genie_approvals

    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="mcp-connect-error"
    )

    class ConnectionFailureGateway:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            raise MCPClientError(code="MCP_UNAVAILABLE", outcome_unknown=False)

        async def __aexit__(self, *_args):
            return None

    monkeypatch.setattr(genie_approvals, "McpToolGateway", ConnectionFailureGateway)
    response = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/approve",
        headers=context["headers"],
        cookies={"twiggy_genie_session": context["cookie"]},
    )
    audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == context["pending_id"]
        )
    )
    assert response.status_code == 409, response.text
    assert audit.outcome == "PLACEMENT_FAILED"
    assert session.get(GeniePendingOrder, context["pending_id"]).status == "FAILED"

    unknown_context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="mcp-unknown"
    )
    calls = []

    class UnknownGateway(PlacementGateway):
        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            raise MCPClientError(code="MCP_UNAVAILABLE", outcome_unknown=True)

    monkeypatch.setattr(genie_approvals, "McpToolGateway", UnknownGateway)
    unknown_response = client.post(
        f"/api/genie/pending-orders/{unknown_context['pending_id']}/approve",
        headers=unknown_context["headers"],
        cookies={"twiggy_genie_session": unknown_context["cookie"]},
    )
    unknown_audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == unknown_context["pending_id"]
        )
    )
    assert unknown_response.status_code == 409
    assert unknown_audit.outcome == "OUTCOME_UNKNOWN"
    assert session.get(GeniePendingOrder, unknown_context["pending_id"]).status == "OUTCOME_UNKNOWN"
    assert len(calls) == 1

    duplicate = client.post(
        f"/api/genie/pending-orders/{unknown_context['pending_id']}/approve",
        headers=unknown_context["headers"],
        cookies={"twiggy_genie_session": unknown_context["cookie"]},
    )
    audits = session.scalars(
        select(GenieApprovalAudit)
        .where(GenieApprovalAudit.pending_order_id == unknown_context["pending_id"])
        .order_by(GenieApprovalAudit.created_at)
    ).all()
    assert duplicate.status_code == 409
    assert [row.outcome for row in audits] == ["OUTCOME_UNKNOWN", "OUTCOME_UNKNOWN"]
    assert len(calls) == 1


def test_audit_finalization_retry_preserves_placed_response_and_request_correlation(
    client, session, monkeypatch, caplog
):
    from backend.app.api import genie as genie_api
    from backend.app.models import GenieApprovalAudit

    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="audit-finalize-retry"
    )
    finish = genie_api.finish_approval_audit
    attempts = 0
    initial_outcomes = []

    def fail_once_then_finalize(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            current_audit = session.scalar(
                select(GenieApprovalAudit).where(
                    GenieApprovalAudit.pending_order_id == context["pending_id"]
                )
            )
            initial_outcomes.append(current_audit.outcome)
            raise RuntimeError("audit store unavailable")
        return finish(*args, **kwargs)

    monkeypatch.setattr(genie_api, "finish_approval_audit", fail_once_then_finalize)
    response = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/approve",
        headers={**context["headers"], "X-Request-ID": "not-trusted"},
        cookies={"twiggy_genie_session": context["cookie"]},
    )
    request_id = uuid.UUID(response.headers["X-Request-ID"])
    audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == context["pending_id"]
        )
    )

    assert response.status_code == 200
    assert response.json()["status"] == "PLACED"
    assert audit.outcome == "PLACED"
    assert audit.request_id == request_id
    assert attempts == 2
    assert initial_outcomes == ["PROCESSING"]
    assert any(
        getattr(record, "request_id", None) == str(request_id)
        and getattr(record, "outcome", None) == "PLACED"
        for record in caplog.records
    )
    assert "not-trusted" not in caplog.text
    assert f"{context['pending_id']}-confirmation-secret" not in caplog.text + str(audit)


def test_successful_rejection_has_terminal_audit_and_correlated_response(
    client, session, monkeypatch, caplog
):
    from backend.app.models import GenieApprovalAudit

    caplog.set_level("INFO")
    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="successful-reject"
    )
    response = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/reject",
        headers=context["headers"],
        cookies={"twiggy_genie_session": context["cookie"]},
    )
    request_id = uuid.UUID(response.headers["X-Request-ID"])
    audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == context["pending_id"]
        )
    )

    assert response.status_code == 200
    assert response.json()["status"] == "REJECTED"
    assert audit.outcome == "REJECTED"
    assert audit.request_id == request_id
    assert any(
        getattr(record, "request_id", None) == str(request_id)
        and getattr(record, "action", None) == "REJECT"
        and getattr(record, "outcome", None) == "REJECTED"
        for record in caplog.records
    )
    assert f"{context['pending_id']}-confirmation-secret" not in response.text + str(audit)


def test_high_value_acknowledgement_and_rejection_failures_are_terminal(
    client, session, monkeypatch
):
    from backend.app.api import genie as genie_api
    from backend.app.models import GenieApprovalAudit

    high_value = create_browser_pending_order(
        client, session, monkeypatch, total_paise=200_100, key="ack-failure"
    )
    pending = session.get(GeniePendingOrder, high_value["pending_id"])
    pending.status = "AWAITING_HIGH_VALUE_ACK"
    pending.approved_at = datetime.now(UTC)
    session.commit()
    monkeypatch.setattr(
        genie_api,
        "acknowledge_high_value",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("ack failure detail")),
    )
    ack_response = client.post(
        f"/api/genie/pending-orders/{high_value['pending_id']}/acknowledge-high-value",
        headers=high_value["headers"],
        cookies={"twiggy_genie_session": high_value["cookie"]},
    )
    ack_audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == high_value["pending_id"]
        )
    )
    assert ack_response.status_code == 500
    assert ack_audit.outcome == "ACTION_FAILED"
    assert (
        session.get(GeniePendingOrder, high_value["pending_id"]).status == "AWAITING_HIGH_VALUE_ACK"
    )
    assert "ack failure detail" not in ack_response.text

    rejection = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="reject-failure"
    )
    monkeypatch.setattr(
        genie_api,
        "reject_pending_order",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("reject failure detail")),
    )
    reject_response = client.post(
        f"/api/genie/pending-orders/{rejection['pending_id']}/reject",
        headers=rejection["headers"],
        cookies={"twiggy_genie_session": rejection["cookie"]},
    )
    reject_audit = session.scalar(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == rejection["pending_id"]
        )
    )
    assert reject_response.status_code == 500
    assert reject_audit.outcome == "ACTION_FAILED"
    assert session.get(GeniePendingOrder, rejection["pending_id"]).status == "PENDING_APPROVAL"
    assert "reject failure detail" not in reject_response.text


def test_unknown_outcome_status_refresh_is_owner_scoped_and_never_calls_mcp(
    client, session, monkeypatch
):
    from backend.app.services import genie_approvals

    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="unknown-status-refresh"
    )
    row = session.get(GeniePendingOrder, context["pending_id"])
    row.status = "OUTCOME_UNKNOWN"
    row.last_error_code = "MCP_UNAVAILABLE"
    session.commit()
    calls = []

    def forbidden_gateway(**_kwargs):
        calls.append("gateway-created")
        raise AssertionError("status refresh must not invoke MCP")

    monkeypatch.setattr(genie_approvals, "McpToolGateway", forbidden_gateway)
    response = client.get(
        f"/api/genie/pending-orders/{context['pending_id']}",
        headers=context["headers"],
        cookies={"twiggy_genie_session": context["cookie"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "OUTCOME_UNKNOWN"
    assert response.json()["order_id"] is None
    assert "confirmation_id" not in response.text
    assert calls == []
