from __future__ import annotations

import asyncio
import base64
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import sessionmaker

from backend.app.core.config import settings
from backend.app.models import (
    GenieConversation,
    GeniePendingOrder,
    GenieToolExecution,
    GenieTurn,
    User,
)
from backend.app.services.genie_approvals import PendingOrderConflict, approve_pending_order
from backend.app.services.genie_conversations import create_conversation
from backend.app.services.genie_mcp_client import ToolCallOutcome
from backend.app.services.genie_turns import create_or_get_turn
from backend.tests.commerce_helpers import add_user
from backend.tests.test_genie_phase4 import preview_payload


@pytest.mark.postgres
def test_postgres_concurrent_approval_claim_calls_mcp_at_most_once(
    postgres_test_engine, monkeypatch
):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"k" * 32).decode()
    )
    factory = sessionmaker(bind=postgres_test_engine, expire_on_commit=False)
    with factory() as setup:
        user = add_user(setup)
        user_id = user.user_id
        conversation = create_conversation(setup, user_id=user_id)
        turn, _ = create_or_get_turn(
            setup,
            user_id=user_id,
            conversation_id=conversation.id,
            idempotency_key=f"pg-approval-{uuid.uuid4()}",
            user_message="preview cart",
        )
        from backend.app.services.genie_approvals import capture_preview

        preview = capture_preview(
            setup,
            user_id=user_id,
            conversation_id=conversation.id,
            turn_id=turn.id,
            structured_content=preview_payload(100_000),
        )
        pending_id = uuid.UUID(preview["pending_order_id"])
        turn_id = turn.id
        conversation_id = conversation.id

    calls = []
    calls_lock = threading.Lock()

    class SlowRejectingGateway:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call_tool(self, name, arguments):
            with calls_lock:
                calls.append((name, arguments))
            await asyncio.sleep(0.15)
            return ToolCallOutcome(
                tool=name,
                ok=False,
                is_error=True,
                error_code="TEST_REJECTION",
                error_message="safe test rejection",
            )

    def approve_once():
        with factory() as db:
            try:
                asyncio.run(
                    approve_pending_order(
                        db,
                        user_id=user_id,
                        pending_order_id=pending_id,
                        bearer_token="local-test-token",
                        gateway_factory=lambda **kwargs: SlowRejectingGateway(**kwargs),
                    )
                )
            except PendingOrderConflict:
                return "rejected"
            return "unexpected"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _index: approve_once(), range(2)))
        assert results == ["rejected", "rejected"]
        assert len(calls) == 1
        with factory() as verify:
            row = verify.get(GeniePendingOrder, pending_id)
            assert row.status == "FAILED"
            intents = verify.query(GenieToolExecution).filter_by(turn_id=turn_id).all()
            assert len(intents) == 1
            assert intents[0].status == "FAILED"
    finally:
        with factory.begin() as cleanup:
            cleanup.execute(delete(GeniePendingOrder).where(GeniePendingOrder.user_id == user_id))
            cleanup.execute(delete(GenieToolExecution).where(GenieToolExecution.turn_id == turn_id))
            cleanup.execute(delete(GenieTurn).where(GenieTurn.id == turn_id))
            cleanup.execute(
                delete(GenieConversation).where(GenieConversation.id == conversation_id)
            )
            cleanup.execute(delete(User).where(User.id == user_id))
