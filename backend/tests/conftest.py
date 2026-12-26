import ipaddress
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.core.database import get_db
from backend.app.core.db_urls import (
    disposable_test_database_marker,
    is_disposable_test_database_name,
    validate_test_database_urls,
)
from backend.app.models import Base


@pytest.fixture
def engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def session(engine):
    Session = sessionmaker(bind=engine)
    s = Session()
    yield s
    s.close()


@pytest.fixture
def client(session):
    """TestClient wired to the in-memory SQLite session (non-PostgreSQL API tests)."""
    from backend.app.main import app

    def override_db():
        yield session

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def postgres_test_engine():
    """Connect only after the explicit test URL passes target validation."""
    from sqlalchemy import create_engine, text

    test_url = os.environ.get("TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("TEST_DATABASE_URL is not configured")
    token = os.environ.get("TWIGGY_PG_TEST_VERIFICATION_TOKEN")
    if not token:
        pytest.fail("disposable PostgreSQL verification token is not configured")
    validated = validate_test_database_urls(os.environ.get("DATABASE_URL"), test_url)
    engine = create_engine(validated, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            database, host, port, marker = connection.execute(
                text(
                    "SELECT current_database(), inet_server_addr()::text, inet_server_port(), "
                    "(SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                    "WHERE datname = current_database())"
                )
            ).one()
            expected = make_url(validated)
            actual_host = ipaddress.ip_interface(host).ip.compressed if host else None
            if expected.host.casefold() == "localhost":
                expected_hosts = {"127.0.0.1", "::1"}
            else:
                expected_hosts = {ipaddress.ip_address(expected.host).compressed}
            if (
                not is_disposable_test_database_name(database)
                or database != expected.database
                or actual_host not in expected_hosts
                or not ipaddress.ip_address(actual_host).is_loopback
                or port != expected.port
                or marker != disposable_test_database_marker(database, token)
            ):
                raise RuntimeError("PostgreSQL disposable test identity or marker mismatch")
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
            if revision != "0007":
                raise RuntimeError(
                    "PostgreSQL disposable test database must already be migrated to 0007"
                )
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def postgres_session(postgres_test_engine):
    """Use an outer rollback transaction; app Session.commit() stays in a savepoint."""
    connection = postgres_test_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        rollback_probe = session.info.get("rollback_probe")
        session.close()
        transaction.rollback()
        connection.close()
        if rollback_probe is not None:
            from sqlalchemy import text

            with postgres_test_engine.connect() as observer:
                visible = observer.execute(
                    text("SELECT count(*) FROM users WHERE id = :user_id"),
                    {"user_id": rollback_probe},
                ).scalar_one()
            if visible != 0:
                raise AssertionError("outer fixture rollback left test user persisted")


@pytest.fixture
def postgres_client(postgres_session):
    from backend.app.main import app

    def override_db():
        yield postgres_session

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db, None)


def pytest_collection_modifyitems(config, items):
    if config.getoption("-m") == "postgres":
        missing = [
            name
            for name in ("TEST_DATABASE_URL", "TWIGGY_PG_TEST_VERIFICATION_TOKEN")
            if not os.environ.get(name)
        ]
        if missing:
            pytest.exit(
                "-m postgres requires a runner-created database URL and verification token; "
                "refusing to fall back",
                returncode=4,
            )
