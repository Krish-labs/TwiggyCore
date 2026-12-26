"""Regression tests for graph SafeEvent persistence turn association."""

from __future__ import annotations

import uuid

from sqlalchemy import select

from backend.app.agents.state import SafeEvent
from backend.app.models import GenieConversationEvent
from backend.app.services.genie_agent import persist_graph_events
from backend.app.services.genie_conversations import create_conversation
from backend.tests.commerce_helpers import add_user


def test_persist_graph_events_associates_turn_id_and_drops_non_policy_events(session):
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn_id = uuid.uuid4()
    events = [
        SafeEvent(
            event_type="tool.blocked",
            payload={"tool": "place_order", "code": "APPROVAL_REQUIRED", "status": "blocked"},
        ),
        SafeEvent(
            event_type="agent.error", payload={"code": "MODEL_UNAVAILABLE", "stage": "model"}
        ),
        SafeEvent(event_type="model.thought", payload={"reasoning": "internal"}),
    ]
    persist_graph_events(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        events=events,
        turn_id=turn_id,
    )
    rows = session.scalars(
        select(GenieConversationEvent).where(
            GenieConversationEvent.conversation_id == conversation.id
        )
    ).all()
    assert [row.event_type for row in rows] == ["tool.blocked", "agent.error"]
    for row in rows:
        assert row.payload["turn_id"] == str(turn_id)


def test_persist_graph_events_without_turn_id_keeps_payloads_intact(session):
    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    events = [SafeEvent(event_type="agent.completed", payload={"model_calls": 1})]
    persist_graph_events(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        events=events,
    )
    rows = session.scalars(
        select(GenieConversationEvent).where(
            GenieConversationEvent.conversation_id == conversation.id
        )
    ).all()
    assert len(rows) == 1
    assert rows[0].payload == {"model_calls": 1}
