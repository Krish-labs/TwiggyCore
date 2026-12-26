"""Regression tests for high-value acknowledgement idempotency."""

from __future__ import annotations

import asyncio
import base64

import pytest

from backend.app.core.config import settings
from backend.app.models import GeniePendingOrder
from backend.app.services.genie_approvals import (
    PendingOrderConflict,
    acknowledge_high_value,
    approve_pending_order,
)
from backend.app.services.genie_conversations import create_conversation
from backend.app.services.genie_turns import create_or_get_turn
from backend.tests.commerce_helpers import add_user


def _setup(session, total_paise=200_100):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key=f"high-{total_paise}",
        user_message="preview cart",
    )
    pending_order_id, _ = create_pending(
        session, user.user_id, conversation.id, turn.id, total_paise
    )
    return user, pending_order_id


def test_duplicate_acknowledgement_after_placement_returns_existing_result(session, monkeypatch):
    from backend.tests.test_genie_phase4 import PlacementGateway

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"d" * 32).decode()
    )
    user, pending_order_id = _setup(session)
    gateway = PlacementGateway(mcp_url="http://mcp", bearer_token="secret", timeout_seconds=5)
    approval = asyncio.run(
        approve_pending_order(
            session,
            user_id=user.user_id,
            pending_order_id=pending_order_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert approval["status"] == "AWAITING_HIGH_VALUE_ACK"
    first = asyncio.run(
        acknowledge_high_value(
            session,
            user_id=user.user_id,
            pending_order_id=pending_order_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert first["status"] == "PLACED"
    assert len(gateway.calls) == 1

    duplicate = asyncio.run(
        acknowledge_high_value(
            session,
            user_id=user.user_id,
            pending_order_id=pending_order_id,
            bearer_token="secret",
            gateway_factory=lambda **kwargs: gateway,
        )
    )
    assert duplicate["status"] == "PLACED"
    assert duplicate["order_id"] == first["order_id"]
    assert len(gateway.calls) == 1


def test_acknowledgement_before_approval_is_rejected(session, monkeypatch):
    from backend.tests.test_genie_phase4 import PlacementGateway

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"d" * 32).decode()
    )
    user, pending_order_id = _setup(session)
    gateway = PlacementGateway(mcp_url="http://mcp", bearer_token="secret", timeout_seconds=5)
    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            acknowledge_high_value(
                session,
                user_id=user.user_id,
                pending_order_id=pending_order_id,
                bearer_token="secret",
                gateway_factory=lambda **kwargs: gateway,
            )
        )
    assert len(gateway.calls) == 0


def test_repeated_acknowledgement_for_a_row_that_is_not_placed_is_not_a_success(
    session, monkeypatch
):
    from backend.tests.test_genie_phase4 import PlacementGateway

    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"d" * 32).decode()
    )
    user, pending_order_id = _setup(session)
    gateway = PlacementGateway(mcp_url="http://mcp", bearer_token="secret", timeout_seconds=5)
    row = session.get(GeniePendingOrder, pending_order_id)
    row.status = "READY_TO_PLACE"
    row.high_value_acknowledged_at = None
    session.commit()
    with pytest.raises(PendingOrderConflict):
        asyncio.run(
            acknowledge_high_value(
                session,
                user_id=user.user_id,
                pending_order_id=pending_order_id,
                bearer_token="secret",
                gateway_factory=lambda **kwargs: gateway,
            )
        )
    assert row.status == "READY_TO_PLACE"
    assert len(gateway.calls) == 0
