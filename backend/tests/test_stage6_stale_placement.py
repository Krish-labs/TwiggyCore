"""Regression tests for the stale PLACING state recovery race."""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from backend.app.core.config import settings
from backend.app.models import GeniePendingOrder, GenieToolExecution
from backend.app.services.genie_approvals import get_pending_order
from backend.app.services.genie_conversations import create_conversation
from backend.app.services.genie_turns import create_or_get_turn
from backend.tests.commerce_helpers import add_user


@pytest.fixture(autouse=True)
def _genie_encryption_key(monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"g" * 32).decode()
    )


def _stale_placing_row(session, user_id, conversation_id, turn_id, pending_order_id):
    row = session.get(GeniePendingOrder, pending_order_id)
    row.status = "PLACING"
    row.placement_started_at = datetime.now(UTC) - timedelta(minutes=11)
    session.commit()
    # Prime the session identity map so later reads observe the stale
    # in-memory status even though the database moved on.
    assert session.get(GeniePendingOrder, pending_order_id) is not None
    return row


def test_stale_recovery_does_not_overwrite_a_placed_row(session):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="stale-placed",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 10_000)
    _stale_placing_row(session, user.user_id, conversation.id, turn.id, pending_order_id)

    # A concurrent placement succeeds after the status read.
    session.execute(
        update(GeniePendingOrder)
        .where(GeniePendingOrder.id == pending_order_id)
        .values(status="PLACED", placed_order_id=uuid.uuid4())
    )
    session.commit()

    row = get_pending_order(session, user_id=user.user_id, pending_order_id=pending_order_id)
    assert row.status == "PLACED"
    assert row.placed_order_id is not None


def test_stale_recovery_marks_outcome_unknown_when_execution_intent_exists(session):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="stale-intent",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 10_000)
    _stale_placing_row(session, user.user_id, conversation.id, turn.id, pending_order_id)
    session.add(
        GenieToolExecution(
            turn_id=turn.id,
            call_key="place-1",
            tool_name="place_order",
            status="STARTED",
        )
    )
    session.commit()

    row = get_pending_order(session, user_id=user.user_id, pending_order_id=pending_order_id)
    assert row.status == "OUTCOME_UNKNOWN"
    assert row.last_error_code == "PLACEMENT_INTERRUPTED"
    intent = session.scalar(select(GenieToolExecution).where(GenieToolExecution.turn_id == turn.id))
    assert intent.status == "OUTCOME_UNKNOWN"
    assert intent.error_code == "PLACEMENT_INTERRUPTED"


def test_stale_recovery_without_execution_intent_preserves_uncertainty(session):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="stale-no-intent",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 10_000)
    _stale_placing_row(session, user.user_id, conversation.id, turn.id, pending_order_id)

    row = get_pending_order(session, user_id=user.user_id, pending_order_id=pending_order_id)
    assert row.status == "OUTCOME_UNKNOWN"
    assert row.last_error_code == "PLACEMENT_INTERRUPTED"
    intents = session.scalars(
        select(GenieToolExecution).where(GenieToolExecution.turn_id == turn.id)
    ).all()
    assert intents == []


def test_terminal_pending_order_is_not_overwritten_by_stale_recovery(session):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="terminal-stale",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 10_000)
    row = session.get(GeniePendingOrder, pending_order_id)
    row.status = "PLACED"
    row.placed_order_id = uuid.uuid4()
    row.placement_started_at = datetime.now(UTC) - timedelta(minutes=11)
    session.commit()

    result = get_pending_order(session, user_id=user.user_id, pending_order_id=pending_order_id)
    assert result.status == "PLACED"
    assert result.last_error_code is None


def test_repeated_stale_recovery_is_idempotent(session):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="stale-idempotent",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(session, user.user_id, conversation.id, turn.id, 10_000)
    _stale_placing_row(session, user.user_id, conversation.id, turn.id, pending_order_id)
    session.add(
        GenieToolExecution(
            turn_id=turn.id,
            call_key="place-1",
            tool_name="place_order",
            status="STARTED",
        )
    )
    session.commit()

    first = get_pending_order(session, user_id=user.user_id, pending_order_id=pending_order_id)
    second = get_pending_order(session, user_id=user.user_id, pending_order_id=pending_order_id)
    assert first.status == "OUTCOME_UNKNOWN"
    assert second.status == "OUTCOME_UNKNOWN"
    intents = session.scalars(
        select(GenieToolExecution).where(GenieToolExecution.turn_id == turn.id)
    ).all()
    assert len(intents) == 1
    assert intents[0].status == "OUTCOME_UNKNOWN"
