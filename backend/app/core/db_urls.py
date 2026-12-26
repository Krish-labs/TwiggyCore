import hashlib
import ipaddress
import re

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

_TEST_DATABASE_PREFIX = "twiggy_genie_audit_verify_"
_TEST_DATABASE_SUFFIX = re.compile(r"[0-9a-f]{32}\Z")
_TEST_PORT = 5432
_LOCAL_TEST_HOSTS = {"localhost", "127.0.0.1", "::1"}
PROTECTED_DATABASE_NAMES = frozenset({"twiggy_genie", "twiggy_genie_test", "schedulai"})
_DEVELOPMENT_DATABASE_NAME = "twiggy_genie"
_DEVELOPMENT_PORT = 5432


def _normalized_host(host: str) -> str:
    normalized = host.rstrip(".").casefold()
    return "loopback" if normalized in _LOCAL_TEST_HOSTS else normalized


class DatabaseConfigurationError(ValueError):
    """Safe configuration error that never includes credentials or a full URL."""


def _parse_target(raw: str | None, name: str):
    if not raw:
        raise DatabaseConfigurationError(f"{name} is required")
    try:
        url = make_url(raw)
        port = url.port
    except Exception:
        raise DatabaseConfigurationError(f"{name} is malformed") from None
    if url.drivername != "postgresql+psycopg2":
        raise DatabaseConfigurationError(f"{name} must use postgresql+psycopg2")
    if not url.host or not url.host.strip():
        raise DatabaseConfigurationError(f"{name} must specify a host")
    if port is None or not 1 <= port <= 65535:
        raise DatabaseConfigurationError(f"{name} must specify a valid port")
    if url.query:
        raise DatabaseConfigurationError(f"{name} must not set connection overrides")
    return url, (_normalized_host(url.host), port, (url.database or "").casefold())


def is_disposable_test_database_name(database_name: str | None) -> bool:
    if not database_name or database_name.casefold() in PROTECTED_DATABASE_NAMES:
        return False
    if not database_name.startswith(_TEST_DATABASE_PREFIX):
        return False
    suffix = database_name[len(_TEST_DATABASE_PREFIX) :]
    return _TEST_DATABASE_SUFFIX.fullmatch(suffix) is not None


def disposable_test_database_marker(database_name: str, token: str) -> str:
    if not is_disposable_test_database_name(database_name) or len(token) < 32:
        raise ValueError("a valid disposable test database name and token are required")
    digest = hashlib.sha256(f"{database_name}:{token}".encode("utf-8")).hexdigest()
    return f"twiggy_genie_audit_verify:v1:{database_name}:{digest}"


def validate_test_database_urls(database_url: str | None, test_database_url: str | None) -> URL:
    _, dev_target = _parse_target(database_url, "DATABASE_URL")
    test_url, test_target = _parse_target(test_database_url, "TEST_DATABASE_URL")
    database_name = test_url.database or ""
    if database_name.casefold() in PROTECTED_DATABASE_NAMES:
        raise DatabaseConfigurationError("TEST_DATABASE_URL targets a protected database")
    if not is_disposable_test_database_name(database_name):
        raise DatabaseConfigurationError(
            "TEST_DATABASE_URL must target a runner-created disposable database"
        )
    if test_url.query:
        raise DatabaseConfigurationError("TEST_DATABASE_URL query options are not allowed")
    host = test_url.host.rstrip(".").casefold()
    if host not in _LOCAL_TEST_HOSTS:
        raise DatabaseConfigurationError("TEST_DATABASE_URL must use a local loopback host")
    if test_url.port != _TEST_PORT:
        raise DatabaseConfigurationError(f"TEST_DATABASE_URL must use port {_TEST_PORT}")
    if test_target == dev_target:
        raise DatabaseConfigurationError("TEST_DATABASE_URL must target a different database")
    return test_url


def verify_disposable_test_database_marker(test_url: URL, token: str | None) -> None:
    """Verify the capability marker from local PostgreSQL metadata before target access."""
    if not token or len(token) < 32:
        raise DatabaseConfigurationError("disposable test database verification token is required")
    database_name = test_url.database or ""
    if not is_disposable_test_database_name(database_name):
        raise DatabaseConfigurationError("test database name is not disposable")
    expected_marker = disposable_test_database_marker(database_name, token)
    admin_url = test_url.set(database="postgres")
    engine = create_engine(admin_url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as connection:
            current_database, server_address, server_port, marker = connection.execute(
                text(
                    "SELECT current_database(), inet_server_addr()::text, inet_server_port(), "
                    "(SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                    "WHERE datname = :database_name)"
                ),
                {"database_name": database_name},
            ).one()
        if current_database != "postgres" or server_address is None:
            raise DatabaseConfigurationError("local PostgreSQL identity could not be verified")
        actual_address = ipaddress.ip_interface(server_address).ip
        expected_host = test_url.host.rstrip(".").casefold()
        if (
            not actual_address.is_loopback
            or server_port != _TEST_PORT
            or (expected_host != "localhost" and actual_address.compressed != expected_host)
            or marker != expected_marker
        ):
            raise DatabaseConfigurationError("disposable test database marker did not match")
    except DatabaseConfigurationError:
        raise
    except Exception:
        raise DatabaseConfigurationError(
            "disposable test database marker could not be verified on local PostgreSQL"
        ) from None
    finally:
        engine.dispose()


def validate_migration_target_url(database_url: str | None) -> URL:
    """Validate the explicit local development migration target statically.

    ``MIGRATION_TARGET=development`` is restricted to loopback PostgreSQL on
    port 5432 targeting the recorded local development database
    ``twiggy_genie``. Other hosts, ports, database names, drivers and query
    connection overrides fail closed before any connection attempt. This guard
    cannot prove OS-level host resolution, PostgreSQL server identity, or role
    ownership without connecting; an operator must still verify the redacted
    target identity before running Alembic.
    """
    url, (host, port, database) = _parse_target(database_url, "DATABASE_URL")
    if host != "loopback":
        raise DatabaseConfigurationError("development migration target must use a loopback host")
    if port != _DEVELOPMENT_PORT:
        raise DatabaseConfigurationError(
            f"development migration target must use port {_DEVELOPMENT_PORT}"
        )
    if (database or "").casefold() != _DEVELOPMENT_DATABASE_NAME:
        raise DatabaseConfigurationError(
            "development migration target must be the local twiggy_genie database"
        )
    return url


def validate_production_database_target(database_url: str | None) -> URL:
    """Validate a production database URL: PostgreSQL, remote host, no overrides."""
    url, (host, _port, database) = _parse_target(database_url, "DATABASE_URL")
    if host == "loopback":
        raise DatabaseConfigurationError("production DATABASE_URL must not use a loopback host")
    if (database or "").casefold() in PROTECTED_DATABASE_NAMES:
        raise DatabaseConfigurationError(
            "production DATABASE_URL must not target a protected database"
        )
    return url


def validate_production_migration_target(app_env: str | None, database_url: str | None) -> URL:
    """Validate production migration intent without connecting or exposing credentials."""
    if (app_env or "").strip().casefold() != "production":
        raise DatabaseConfigurationError("APP_ENV=production is required for production migrations")
    return validate_production_database_target(database_url)
