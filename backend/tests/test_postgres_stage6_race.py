"""PostgreSQL-specific race regression tests (added but not executed here).

These tests require the runner-created disposable PostgreSQL test database
(``TEST_DATABASE_URL`` and the verification token). They are marked with the
``postgres`` marker and must be run explicitly with the token configured.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from backend.app.models import GeniePendingOrder
from backend.app.services.genie_approvals import get_pending_order
from backend.app.services.genie_conversations import create_conversation
from backend.app.services.genie_turns import create_or_get_turn
from backend.tests.commerce_helpers import add_user
from backend.tests.test_genie_phase4 import create_pending


@pytest.fixture
def race_engine(postgres_test_engine):
    Session = sessionmaker(bind=postgres_test_engine, expire_on_commit=False)
    yield Session
    Session = None


@pytest.mark.postgres
def test_postgres_stale_recovery_does_not_overwrite_a_placed_row(race_engine):
    user = add_user(race_engine())
    conversation = create_conversation(race_engine(), user_id=user.user_id)
    turn, _ = create_or_get_turn(
        race_engine(),
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key="postgres-race",
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(
        race_engine(), user.user_id, conversation.id, turn.id, 10_000
    )

    first = race_engine()
    row = first.get(GeniePendingOrder, pending_order_id)
    row.status = "PLACING"
    row.placement_started_at = datetime.now(UTC) - timedelta(minutes=11)
    first.commit()

    second = race_engine()
    second.execute(
        update(GeniePendingOrder)
        .where(GeniePendingOrder.id == pending_order_id)
        .values(status="PLACED", placed_order_id=uuid4())
    )
    second.commit()

    result = get_pending_order(second, user_id=user.user_id, pending_order_id=pending_order_id)
    assert result.status == "PLACED"
    assert result.placed_order_id is not None
