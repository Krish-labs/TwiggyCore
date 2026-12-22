import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from backend.app.api import routes as auth_routes
from backend.app.models import Order, OrderConfirmation, UserProfile
from backend.app.services import carts as cart_service
from backend.app.services import orders as order_service
from backend.app.services import restaurants as restaurant_service
from backend.tests.commerce_helpers import (
    OPEN_NOW,
    add_user,
    auth_headers,
)
from backend.tests.order_helpers import (
    AFTER_TTL,
    cart_row,
    preview,
    seed_order_catalog,
)

_REAL_DATETIME = datetime


class _NaiveUTCDateTime(_REAL_DATETIME):
    @classmethod
    def now(cls, tz=None):
        return _REAL_DATETIME.now(UTC).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(restaurant_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(cart_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(order_service, "ist_now", lambda: OPEN_NOW)
    monkeypatch.setattr(auth_routes, "datetime", _NaiveUTCDateTime)


def _assert_error(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"detail"}
    detail = body["detail"]
    assert set(detail) == {"code", "message", "details"}
    assert detail["code"] == code
    assert isinstance(detail["message"], str) and detail["message"]
    assert isinstance(detail["details"], dict)
    return detail


@pytest.fixture
def order_user(session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=100000)
    cart_service.add_cart_item(session, user.user_id, "D1", 2, now=OPEN_NOW)
    return user


def _preview_api(client, user, **payload):
    return client.post(
        "/api/v1/orders/preview", json=payload or None, headers=auth_headers(user.token)
    )


def _place_api(client, user, confirmation_id, **extra):
    return client.post(
        "/api/v1/orders",
        json={"confirmation_id": confirmation_id, **extra},
        headers=auth_headers(user.token),
    )


def test_six_order_endpoints_require_bearer_auth(client, order_user):
    order_id = str(uuid.uuid4())
    endpoints = [
        ("post", "/api/v1/orders/preview", {}),
        ("post", "/api/v1/orders", {"confirmation_id": "x"}),
        ("get", "/api/v1/orders", None),
        ("get", f"/api/v1/orders/{order_id}", None),
        ("post", f"/api/v1/orders/{order_id}/track", None),
        ("post", f"/api/v1/orders/{order_id}/cancel", None),
    ]
    for method, path, payload in endpoints:
        kwargs = {"json": payload} if payload is not None else {}
        missing = getattr(client, method)(path, **kwargs)
        assert missing.status_code == 401, (method, path, missing.text)
        invalid = getattr(client, method)(
            path, headers={"Authorization": "Bearer not-a-real-token"}, **kwargs
        )
        assert invalid.status_code == 401, (method, path, invalid.text)


def test_preview_and_place_flow_and_replay(client, order_user, session):
    headers = auth_headers(order_user.token)
    preview_response = client.post("/api/v1/orders/preview", headers=headers)
    assert preview_response.status_code == 200, preview_response.text
    preview_body = preview_response.json()
    cart = cart_row(session, order_user.user_id)
    assert preview_body["cart_id"] == str(cart.id)
    assert preview_body["delivery"]["city"] == "Bengaluru"
    assert preview_body["effective_budget_paise"] == 100000
    assert preview_body["requires_high_value_confirmation"] is False
    assert preview_body["expires_in_seconds"] == 900
    assert preview_body["total_paise"] == 20000

    placed = _place_api(client, order_user, preview_body["confirmation_id"])
    assert placed.status_code == 201, placed.text
    order = placed.json()
    assert order["status"] == "PLACED"
    assert order["order_id"]
    assert order["total_paise"] == 20000
    assert order["delivery"]["city"] == "Bengaluru"
    assert order["items"][0]["name"] == "Plain Dosa"

    replay = _place_api(client, order_user, preview_body["confirmation_id"])
    assert replay.status_code == 200, replay.text
    assert replay.json()["order_id"] == order["order_id"]
    assert session.query(Order).count() == 1

    listed = client.get("/api/v1/orders", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    assert listed.json()["orders"][0]["order_id"] == order["order_id"]
    detail = client.get(f"/api/v1/orders/{order['order_id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["order_id"] == order["order_id"]
    cart = client.get("/api/v1/cart", headers=headers)
    assert cart.json()["cart_id"] is None


def test_preview_accepts_empty_body_and_rejects_injected_fields(client, order_user, session):
    headers = auth_headers(order_user.token)
    no_body = client.post("/api/v1/orders/preview", headers=headers)
    assert no_body.status_code == 200, no_body.text
    injected = client.post(
        "/api/v1/orders/preview",
        json={"total_paise": 1},
        headers=headers,
    )
    assert injected.status_code == 422
    injected_place = client.post(
        "/api/v1/orders",
        json={
            "confirmation_id": no_body.json()["confirmation_id"],
            "user_id": str(uuid.uuid4()),
        },
        headers=headers,
    )
    assert injected_place.status_code == 422
    string_ack = client.post(
        "/api/v1/orders",
        json={
            "confirmation_id": no_body.json()["confirmation_id"],
            "acknowledge_high_value": "yes",
        },
        headers=headers,
    )
    assert string_ack.status_code == 422
    invalid_budget = client.post(
        "/api/v1/orders/preview",
        json={"per_request_budget_paise": 0},
        headers=headers,
    )
    assert invalid_budget.status_code == 422


def test_missing_unknown_and_other_user_confirmation_api(client, order_user, session):
    headers = auth_headers(order_user.token)
    missing = client.post("/api/v1/orders", json={}, headers=headers)
    assert missing.status_code == 422
    unknown = _place_api(client, order_user, "unknown-token")
    _assert_error(unknown, 404, "CONFIRMATION_NOT_FOUND")

    preview_body = _preview_api(client, order_user).json()
    other = add_user(session)
    foreign = _place_api(client, other, preview_body["confirmation_id"])
    _assert_error(foreign, 404, "CONFIRMATION_NOT_FOUND")
    assert session.query(Order).count() == 0
    assert session.scalar(select(OrderConfirmation).filter_by(consumed_at=None)) is not None

    # Expired confirmation path through the API clock.
    order_service.ist_now = lambda: AFTER_TTL
    expired = _place_api(client, order_user, preview_body["confirmation_id"])
    _assert_error(expired, 409, "CONFIRMATION_EXPIRED")


def test_preview_budget_and_high_value_api(client, session):
    seed_order_catalog(session)
    user = add_user(session, budget_paise=300000)
    cart_service.add_cart_item(session, user.user_id, "DHV", 1, now=OPEN_NOW)
    headers = auth_headers(user.token)

    preview_response = client.post(
        "/api/v1/orders/preview",
        json={"per_request_budget_paise": 500000},
        headers=headers,
    )
    assert preview_response.status_code == 200, preview_response.text
    body = preview_response.json()
    assert body["effective_budget_paise"] == 300000
    assert body["requires_high_value_confirmation"] is True
    assert body["high_value_threshold_paise"] == 200000

    missing_ack = _place_api(client, user, body["confirmation_id"])
    _assert_error(missing_ack, 409, "HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED")
    placed = _place_api(client, user, body["confirmation_id"], acknowledge_high_value=True)
    assert placed.status_code == 201, placed.text
    assert placed.json()["high_value_acknowledged"] is True


def test_delivery_destination_change_rejected_api(client, order_user, session):
    preview_body = _preview_api(client, order_user).json()
    profile = session.get(UserProfile, order_user.user_id)
    profile.address = "99 New Street"
    session.commit()
    rejected = _place_api(client, order_user, preview_body["confirmation_id"])
    detail = _assert_error(rejected, 409, "DELIVERY_DETAILS_CHANGED")
    assert detail["details"] == {"changed_fields": ["address"]}
    fresh = _preview_api(client, order_user)
    assert fresh.status_code == 200
    assert fresh.json()["delivery"]["address"] == "99 New Street"
    placed = _place_api(client, order_user, fresh.json()["confirmation_id"])
    assert placed.status_code == 201
    assert placed.json()["delivery"]["address"] == "99 New Street"


def test_deleted_recreated_identical_cart_api(client, order_user, session):
    headers = auth_headers(order_user.token)
    preview_body = _preview_api(client, order_user).json()
    deleted = client.delete("/api/v1/cart/items/D1", headers=headers)
    assert deleted.status_code == 200, deleted.text
    readded = client.post(
        "/api/v1/cart/items", json={"dish_id": "D1", "quantity": 2}, headers=headers
    )
    assert readded.status_code == 200, readded.text
    assert readded.json()["cart_id"] != preview_body["cart_id"]
    rejected = _place_api(client, order_user, preview_body["confirmation_id"])
    _assert_error(rejected, 409, "CART_CHANGED")
    assert session.query(Order).count() == 0


def test_budget_decrease_after_preview_api(client, order_user, session):
    preview_body = _preview_api(client, order_user).json()
    profile = session.get(UserProfile, order_user.user_id)
    profile.default_budget_paise = 15000
    session.commit()
    rejected = _place_api(client, order_user, preview_body["confirmation_id"])
    detail = _assert_error(rejected, 409, "BUDGET_EXCEEDED")
    assert detail["details"]["budget_paise"] == 15000
    assert detail["details"]["confirmation_effective_budget_paise"] == 100000


def test_order_isolation_and_lifecycle_cancel_api(client, order_user, session):
    headers = auth_headers(order_user.token)
    preview_body = _preview_api(client, order_user).json()
    placed = _place_api(client, order_user, preview_body["confirmation_id"]).json()
    order_id = placed["order_id"]
    other = add_user(session)
    other_headers = auth_headers(other.token)

    assert client.get("/api/v1/orders", headers=other_headers).json() == {
        "count": 0,
        "orders": [],
    }
    for method, path in [
        ("get", f"/api/v1/orders/{order_id}"),
        ("post", f"/api/v1/orders/{order_id}/track"),
        ("post", f"/api/v1/orders/{order_id}/cancel"),
    ]:
        response = getattr(client, method)(path, headers=other_headers)
        _assert_error(response, 404, "ORDER_NOT_FOUND")

    tracked = client.post(f"/api/v1/orders/{order_id}/track", headers=headers)
    assert tracked.status_code == 200
    assert tracked.json()["previous_status"] == "PLACED"
    assert tracked.json()["advanced"] is True
    assert tracked.json()["order"]["status"] == "ACCEPTED"

    cancelled = client.post(f"/api/v1/orders/{order_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    repeat = client.post(f"/api/v1/orders/{order_id}/cancel", headers=headers)
    assert repeat.status_code == 200
    no_advance = client.post(f"/api/v1/orders/{order_id}/track", headers=headers)
    assert no_advance.status_code == 200
    assert no_advance.json()["advanced"] is False

    # New order to test invalid cancellation after PREPARING.
    second_user = add_user(session)
    cart_service.add_cart_item(session, second_user.user_id, "D1", 1, now=OPEN_NOW)
    second_headers = auth_headers(second_user.token)
    second_preview = client.post("/api/v1/orders/preview", headers=second_headers).json()
    second = client.post(
        "/api/v1/orders",
        json={"confirmation_id": second_preview["confirmation_id"]},
        headers=second_headers,
    ).json()
    for _ in range(2):
        assert (
            client.post(
                f"/api/v1/orders/{second['order_id']}/track", headers=second_headers
            ).status_code
            == 200
        )
    blocked = client.post(f"/api/v1/orders/{second['order_id']}/cancel", headers=second_headers)
    detail = _assert_error(blocked, 409, "ORDER_NOT_CANCELLABLE")
    assert detail["details"]["current_status"] == "PREPARING"
    assert detail["details"]["cancellable_statuses"] == ["PLACED", "ACCEPTED"]


def test_purge_endpoint_absent_and_cart_cleared_after_place(session):
    seed_order_catalog(session)
    user = add_user(session)
    cart_service.add_cart_item(session, user.user_id, "D1", 1, now=OPEN_NOW)
    preview_body = preview(session, user.user_id)
    order = order_service.place_order(
        session, user.user_id, preview_body["confirmation_id"], now=OPEN_NOW
    )
    assert order["status"] == "PLACED"
    assert cart_row(session, user.user_id) is None
    assert order_service.purge_expired_confirmations(session, now=AFTER_TTL) == 0
