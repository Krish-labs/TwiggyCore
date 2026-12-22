import hashlib
import hmac
import ipaddress
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session
from starlette.requests import Request

from backend.app.api import routes
from backend.app.core.config import settings
from backend.app.models import ApiRateLimit


@pytest.mark.postgres
def test_rate_limit_atomic_concurrent_requests(postgres_test_engine, monkeypatch):
    # postgres_test_engine validates TEST_DATABASE_URL and verifies the actual
    # database, host, port and revision before this test performs any writes.
    fixed_now = datetime(2030, 5, 17, 12, 34, 20, tzinfo=UTC)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is None else fixed_now.astimezone(tz)

    monkeypatch.setattr(routes, "datetime", FixedDateTime)
    endpoint = f"concurrency-test-{uuid.uuid4().hex}"
    raw_ip = f"198.51.100.{10 + uuid.uuid4().int % 200}"
    normalized_ip = str(ipaddress.ip_address(raw_ip))
    client_key_hash = hmac.new(
        settings.rate_limit_hmac_secret.encode(), normalized_ip.encode(), hashlib.sha256
    ).hexdigest()
    window_start = fixed_now.replace(
        second=(fixed_now.second // settings.rate_limit_window_seconds)
        * settings.rate_limit_window_seconds,
        microsecond=0,
    )
    limit = 5
    worker_count = 16
    barrier = Barrier(worker_count)

    def worker():
        barrier.wait(timeout=10)
        with Session(bind=postgres_test_engine) as session:
            session.execute(text("SET statement_timeout = '10s'"))
            request = Request({"type": "http", "client": (raw_ip, 41000)})
            try:
                routes._rate_limit(session, request, endpoint, limit)
                return "allowed"
            except HTTPException as exc:
                assert exc.status_code == 429
                return "rejected"

    try:
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(worker) for _ in range(worker_count)]
            outcomes = [future.result(timeout=20) for future in futures]

        assert outcomes.count("allowed") == limit
        assert outcomes.count("rejected") == worker_count - limit
        with postgres_test_engine.connect() as observer:
            row = observer.execute(
                select(ApiRateLimit.request_count, ApiRateLimit.client_key_hash).where(
                    ApiRateLimit.endpoint == endpoint,
                    ApiRateLimit.client_key_hash == client_key_hash,
                    ApiRateLimit.window_start == window_start,
                )
            ).one()
            assert row.request_count == worker_count
            assert row.client_key_hash == client_key_hash
            assert row.client_key_hash != raw_ip
            assert observer.execute(
                select(ApiRateLimit.client_key_hash).where(ApiRateLimit.endpoint == endpoint)
            ).scalars().all() == [client_key_hash]
    finally:
        with postgres_test_engine.begin() as cleanup:
            cleanup.execute(
                delete(ApiRateLimit).where(
                    ApiRateLimit.endpoint == endpoint,
                    ApiRateLimit.client_key_hash == client_key_hash,
                )
            )
        with postgres_test_engine.connect() as observer:
            remaining = observer.scalar(
                select(func.count())
                .select_from(ApiRateLimit)
                .where(
                    ApiRateLimit.endpoint == endpoint,
                    ApiRateLimit.client_key_hash == client_key_hash,
                )
            )
        assert remaining == 0


@pytest.mark.postgres
def test_rate_limit_uses_independent_counters_across_window_boundary(
    postgres_test_engine, monkeypatch
):
    before_boundary = datetime(2030, 5, 17, 12, 34, 59, 999999, tzinfo=UTC)
    after_boundary = datetime(2030, 5, 17, 12, 35, 0, tzinfo=UTC)
    clock = {"now": before_boundary}

    class ControlledDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = clock["now"]
            return value if tz is None else value.astimezone(tz)

    monkeypatch.setattr(routes, "datetime", ControlledDateTime)
    endpoint = f"boundary-test-{uuid.uuid4().hex}"
    raw_ip = f"198.51.100.{10 + uuid.uuid4().int % 200}"
    normalized_ip = str(ipaddress.ip_address(raw_ip))
    client_key_hash = hmac.new(
        settings.rate_limit_hmac_secret.encode(), normalized_ip.encode(), hashlib.sha256
    ).hexdigest()
    first_window = before_boundary.replace(
        second=(before_boundary.second // settings.rate_limit_window_seconds)
        * settings.rate_limit_window_seconds,
        microsecond=0,
    )
    second_window = after_boundary.replace(
        second=(after_boundary.second // settings.rate_limit_window_seconds)
        * settings.rate_limit_window_seconds,
        microsecond=0,
    )
    assert first_window == datetime(2030, 5, 17, 12, 34, tzinfo=UTC)
    assert second_window == datetime(2030, 5, 17, 12, 35, tzinfo=UTC)
    assert first_window != second_window

    limit = 2
    request = Request({"type": "http", "client": (raw_ip, 41001)})

    def submit_one():
        with Session(bind=postgres_test_engine) as session:
            session.execute(text("SET statement_timeout = '10s'"))
            try:
                routes._rate_limit(session, request, endpoint, limit)
                return "allowed"
            except HTTPException as exc:
                assert exc.status_code == 429
                return "rejected"

    try:
        clock["now"] = before_boundary
        first_results = [submit_one() for _ in range(limit + 1)]
        clock["now"] = after_boundary
        second_results = [submit_one() for _ in range(limit + 1)]

        assert first_results.count("allowed") == limit
        assert first_results.count("rejected") == 1
        assert second_results.count("allowed") == limit
        assert second_results.count("rejected") == 1

        with postgres_test_engine.connect() as observer:
            rows = observer.execute(
                select(ApiRateLimit.window_start, ApiRateLimit.request_count).where(
                    ApiRateLimit.endpoint == endpoint,
                    ApiRateLimit.client_key_hash == client_key_hash,
                )
            ).all()
        assert {(row.window_start, row.request_count) for row in rows} == {
            (first_window, limit + 1),
            (second_window, limit + 1),
        }
    finally:
        with postgres_test_engine.begin() as cleanup:
            cleanup.execute(
                delete(ApiRateLimit).where(
                    ApiRateLimit.endpoint == endpoint,
                    ApiRateLimit.client_key_hash == client_key_hash,
                )
            )
        with postgres_test_engine.connect() as observer:
            remaining = observer.scalar(
                select(func.count())
                .select_from(ApiRateLimit)
                .where(
                    ApiRateLimit.endpoint == endpoint,
                    ApiRateLimit.client_key_hash == client_key_hash,
                )
            )
        assert remaining == 0
