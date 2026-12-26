"""Regression tests for approval audit reconciliation from persisted state."""

from __future__ import annotations

import base64
import uuid

import pytest

from backend.app.core.config import settings
from backend.app.models import GenieApprovalAudit, GeniePendingOrder
from backend.app.services.genie_approvals import (
    begin_approval_audit,
    reconcile_pending_order_audit,
)
from backend.app.services.genie_conversations import create_conversation
from backend.app.services.genie_turns import create_or_get_turn
from backend.tests.commerce_helpers import add_user


@pytest.fixture(autouse=True)
def _genie_encryption_key(monkeypatch):
    monkeypatch.setattr(
        settings, "genie_token_encryption_key", base64.b64encode(b"g" * 32).decode()
    )


def _setup(session, total_paise=10_000, idempotency_key="audit-base"):
    from backend.tests.test_genie_phase4 import create_pending

    user = add_user(session)
    conversation = create_conversation(session, user_id=user.user_id)
    turn, _ = create_or_get_turn(
        session,
        user_id=user.user_id,
        conversation_id=conversation.id,
        idempotency_key=idempotency_key,
        user_message="preview then approve",
    )
    pending_order_id, _ = create_pending(
        session, user.user_id, conversation.id, turn.id, total_paise
    )
    return user, conversation, turn, pending_order_id


def _begin_processing_audit(session, row, action="APPROVE"):
    request_id = uuid.uuid4()
    return begin_approval_audit(
        db=session,
        row=row,
        action=action,
        request_id=request_id,
    )


def test_reconcile_marks_a_processing_audit_placed_from_pending_state(session):
    user, conversation, turn, pending_order_id = _setup(session)
    row = session.get(GeniePendingOrder, pending_order_id)
    audit = _begin_processing_audit(session, row)
    row.status = "PLACED"
    row.placed_order_id = uuid.uuid4()
    row.last_error_code = None
    session.commit()

    reconcile_pending_order_audit(session, user_id=user.user_id, pending_order_id=pending_order_id)
    session.expire_all()
    updated = session.get(GenieApprovalAudit, audit.id)
    assert updated.outcome == "PLACED"


def test_reconcile_keeps_processing_when_placement_outcome_is_ambiguous(session):
    user, conversation, turn, pending_order_id = _setup(session)
    row = session.get(GeniePendingOrder, pending_order_id)
    audit = _begin_processing_audit(session, row)
    row.status = "PLACING"
    row.placement_started_at = None
    session.commit()

    reconcile_pending_order_audit(session, user_id=user.user_id, pending_order_id=pending_order_id)
    session.expire_all()
    updated = session.get(GenieApprovalAudit, audit.id)
    assert updated.outcome == "PROCESSING"


def test_reconcile_never_marks_a_failed_outcome_when_result_is_unknown(session):
    user, conversation, turn, pending_order_id = _setup(session)
    row = session.get(GeniePendingOrder, pending_order_id)
    audit = _begin_processing_audit(session, row)
    row.status = "OUTCOME_UNKNOWN"
    row.last_error_code = "MCP_UNAVAILABLE"
    session.commit()

    reconcile_pending_order_audit(session, user_id=user.user_id, pending_order_id=pending_order_id)
    session.expire_all()
    updated = session.get(GenieApprovalAudit, audit.id)
    assert updated.outcome == "PROCESSING"


def test_reconcile_sets_placement_failed_from_failed_pending_state(session):
    user, conversation, turn, pending_order_id = _setup(session)
    row = session.get(GeniePendingOrder, pending_order_id)
    audit = _begin_processing_audit(session, row)
    row.status = "FAILED"
    row.last_error_code = "MCP_UNAVAILABLE"
    session.commit()

    reconcile_pending_order_audit(session, user_id=user.user_id, pending_order_id=pending_order_id)
    session.expire_all()
    updated = session.get(GenieApprovalAudit, audit.id)
    assert updated.outcome == "PLACEMENT_FAILED"


def test_reconcile_is_idempotent_for_final_and_unresolved_audits(session):
    user, conversation, turn, pending_order_id = _setup(session)
    row = session.get(GeniePendingOrder, pending_order_id)
    audit = _begin_processing_audit(session, row)
    audit.outcome = "PLACED"
    audit.request_id = uuid.uuid4()
    session.commit()

    reconcile_pending_order_audit(session, user_id=user.user_id, pending_order_id=pending_order_id)
    session.expire_all()
    untouched = session.get(GenieApprovalAudit, audit.id)
    assert untouched.outcome == "PLACED"
    pending = session.get(GeniePendingOrder, pending_order_id)
    assert pending.status in {
        "PENDING_APPROVAL",
        "AWAITING_HIGH_VALUE_ACK",
        "READY_TO_PLACE",
    }


def test_reconcile_preserves_correlation_ids(session):
    user, conversation, turn, pending_order_id = _setup(session)
    row = session.get(GeniePendingOrder, pending_order_id)
    audit = _begin_processing_audit(session, row)
    row.status = "REJECTED"
    row.last_error_code = "SUPERSEDED_BY_NEW_PREVIEW"
    session.commit()

    reconcile_pending_order_audit(session, user_id=user.user_id, pending_order_id=pending_order_id)
    session.expire_all()
    updated = session.get(GenieApprovalAudit, audit.id)
    assert updated.outcome == "REJECTED"
    assert updated.request_id == audit.request_id
    assert updated.action == audit.action
    assert updated.pending_order_id == audit.pending_order_id
    assert updated.turn_id == audit.turn_id
    assert updated.conversation_id == audit.conversation_id
    assert updated.user_id == audit.user_id
