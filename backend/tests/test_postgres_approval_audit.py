import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.app.models import GenieApprovalAudit, GeniePendingOrder
from backend.app.services.genie_approvals import begin_approval_audit
from backend.app.services.genie_mcp_client import ToolCallOutcome
from backend.tests.test_genie_phase4 import create_browser_pending_order


@pytest.mark.postgres
def test_postgres_approval_audit_persists_high_value_and_duplicate_outcomes(
    postgres_client, postgres_session, monkeypatch
):
    client, session = postgres_client, postgres_session
    from backend.app.services import genie_approvals

    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=200_001, key="pg-audit-high-value"
    )
    calls = []

    class UnexpectedGateway:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call_tool(self, name, _arguments):
            calls.append(name)
            raise AssertionError("high-value approval must not invoke the MCP gateway")

    monkeypatch.setattr(genie_approvals, "McpToolGateway", UnexpectedGateway)
    cookies = {"twiggy_genie_session": context["cookie"]}
    first = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/approve",
        headers=context["headers"],
        cookies=cookies,
    )
    second = client.post(
        f"/api/genie/pending-orders/{context['pending_id']}/approve",
        headers=context["headers"],
        cookies=cookies,
    )

    audits = session.scalars(
        select(GenieApprovalAudit).where(
            GenieApprovalAudit.pending_order_id == context["pending_id"]
        )
    ).all()
    pending = session.get(GeniePendingOrder, context["pending_id"])
    assert first.status_code == 200
    assert first.json()["status"] == "AWAITING_HIGH_VALUE_ACK"
    assert second.status_code == 409
    assert pending.status == "AWAITING_HIGH_VALUE_ACK"
    assert {audit.outcome for audit in audits} == {"ACKNOWLEDGEMENT_REQUIRED", "DUPLICATE"}
    assert {str(audit.request_id) for audit in audits} == {
        first.headers["X-Request-ID"],
        second.headers["X-Request-ID"],
    }
    assert len({audit.request_id for audit in audits}) == 2
    assert calls == []
    assert f"{context['pending_id']}-confirmation-secret" not in str(audits)


@pytest.mark.postgres
def test_postgres_exactly_two_thousand_uses_approval_without_extra_ack(
    postgres_client, postgres_session, monkeypatch
):
    client, session = postgres_client, postgres_session
    from backend.app.services import genie_approvals

    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=200_000, key="pg-audit-boundary"
    )
    calls = []

    class RejectedMockGateway:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            return ToolCallOutcome(
                tool=name,
                ok=False,
                is_error=True,
                error_code="TEST_REJECTION",
                error_message="mocked rejection",
            )

    monkeypatch.setattr(genie_approvals, "McpToolGateway", RejectedMockGateway)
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
    assert response.status_code == 409
    assert response.json()["detail"] == "order placement was rejected"
    assert audit.action == "APPROVE"
    assert audit.outcome == "PLACEMENT_FAILED"
    assert len(calls) == 1
    assert calls[0][0] == "place_order"
    assert calls[0][1]["acknowledge_high_value"] is False


@pytest.mark.postgres
def test_postgres_approval_audit_constraints_and_foreign_keys(
    postgres_client, postgres_session, monkeypatch
):
    client, session = postgres_client, postgres_session
    context = create_browser_pending_order(
        client, session, monkeypatch, total_paise=50_000, key="pg-audit-constraints"
    )
    pending = session.get(GeniePendingOrder, context["pending_id"])
    request_id = uuid.uuid4()
    audit = begin_approval_audit(session, row=pending, action="APPROVE", request_id=request_id)
    assert audit.outcome == "PROCESSING"

    valid_references = {
        "user_id": pending.user_id,
        "pending_order_id": pending.id,
        "conversation_id": pending.conversation_id,
        "turn_id": pending.turn_id,
    }

    def assert_rejected(*, action_value="APPROVE", outcome_value="PROCESSING", **overrides):
        values = {**valid_references, **overrides}
        with pytest.raises(IntegrityError):
            with session.begin_nested():
                session.add(
                    GenieApprovalAudit(
                        **values,
                        action=action_value,
                        outcome=outcome_value,
                        request_id=uuid.uuid4(),
                    )
                )
                session.flush()

    assert_rejected(action_value="UNTRUSTED_ACTION")
    assert_rejected(outcome_value="NOT_A_TERMINAL_STATE")
    for foreign_key in valid_references:
        assert_rejected(**{foreign_key: uuid.uuid4()})

    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.add(
                GenieApprovalAudit(
                    **valid_references,
                    action="APPROVE",
                    outcome="PROCESSING",
                    request_id=request_id,
                )
            )
            session.flush()


@pytest.mark.postgres
def test_postgres_concurrent_preview_captures_leave_only_one_active_preview(
    postgres_test_engine, monkeypatch
):
    import base64
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import delete
    from sqlalchemy.orm import Session

    from backend.app.core.config import settings
    from backend.app.models import User
    from backend.app.services.genie_approvals import ACTIVE_PREVIEW_STATES, capture_preview
    from backend.app.services.genie_conversations import create_conversation
    from backend.app.services.genie_turns import create_or_get_turn
    from backend.tests.commerce_helpers import add_user
    from backend.tests.test_genie_phase4 import preview_payload

    encoded_key = base64.b64encode(b"p" * 32).decode()
    monkeypatch.setattr(settings, "genie_token_encryption_key", encoded_key)
    barrier = Barrier(2)
    owner_id = None
    conversation_id = None
    turn_ids = []
    try:
        with Session(bind=postgres_test_engine) as setup:
            owner = add_user(setup)
            owner_id = owner.user_id
            conversation = create_conversation(setup, user_id=owner_id)
            conversation_id = conversation.id
            for index in range(2):
                turn, _ = create_or_get_turn(
                    setup,
                    user_id=owner_id,
                    conversation_id=conversation_id,
                    idempotency_key=f"preview-race-{uuid.uuid4()}-{index}",
                    user_message="preview cart",
                )
                turn_ids.append(turn.id)

        def capture(index):
            with Session(bind=postgres_test_engine) as worker:
                barrier.wait(timeout=10)
                result = capture_preview(
                    worker,
                    user_id=owner_id,
                    conversation_id=conversation_id,
                    turn_id=turn_ids[index],
                    structured_content=preview_payload(
                        50_000, confirmation=f"race-confirmation-{uuid.uuid4()}"
                    ),
                )
                return uuid.UUID(result["pending_order_id"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(capture, index) for index in range(2)]
            pending_ids = [future.result(timeout=30) for future in futures]

        with Session(bind=postgres_test_engine) as observer:
            rows = observer.scalars(
                select(GeniePendingOrder).where(GeniePendingOrder.user_id == owner_id)
            ).all()
            active = [row for row in rows if row.status in ACTIVE_PREVIEW_STATES]
            assert len(rows) == 2
            assert len(active) == 1
            assert {row.id for row in rows} == set(pending_ids)
    finally:
        if owner_id is not None:
            with Session(bind=postgres_test_engine) as cleanup:
                cleanup.execute(
                    delete(GeniePendingOrder).where(GeniePendingOrder.user_id == owner_id)
                )
                cleanup.execute(delete(User).where(User.id == owner_id))
                cleanup.commit()
