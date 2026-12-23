from sqlalchemy.engine import URL, make_url

_TEST_DATABASE = "twiggy_genie_test"
_TEST_PORT = 5432
_LOCAL_TEST_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _normalized_host(host: str) -> str:
    normalized = host.rstrip(".").casefold()
    return "loopback" if normalized in _LOCAL_TEST_HOSTS else normalized


class DatabaseConfigurationError(ValueError):
    """Safe configuration error that never includes credentials or a full URL."""


def _parse_target(raw: str | None, name: str, required_database: str | None = None):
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
    if required_database and url.database != required_database:
        raise DatabaseConfigurationError(f"{name} must target {required_database}")
    if required_database:
        host = url.host.rstrip(".").casefold()
        if host not in _LOCAL_TEST_HOSTS:
            raise DatabaseConfigurationError(f"{name} must use a local loopback host")
        if port != _TEST_PORT:
            raise DatabaseConfigurationError(f"{name} must use port {_TEST_PORT}")
    return url, (_normalized_host(url.host), port, url.database)


def validate_test_database_urls(database_url: str | None, test_database_url: str | None) -> URL:
    _, dev_target = _parse_target(database_url, "DATABASE_URL")
    test_url, test_target = _parse_target(test_database_url, "TEST_DATABASE_URL", _TEST_DATABASE)
    if test_target == dev_target:
        raise DatabaseConfigurationError("TEST_DATABASE_URL must target a different database")
    return test_url


def validate_production_migration_target(app_env: str | None, database_url: str | None) -> URL:
    """Validate production migration intent without connecting or exposing credentials."""
    if (app_env or "").strip().casefold() != "production":
        raise DatabaseConfigurationError("APP_ENV=production is required for production migrations")
    url, (host, _port, database) = _parse_target(database_url, "DATABASE_URL")
    if host == "loopback":
        raise DatabaseConfigurationError("production DATABASE_URL must not use a loopback host")
    if (database or "").casefold() == _TEST_DATABASE:
        raise DatabaseConfigurationError(
            "production DATABASE_URL must not target the test database"
        )
    return url
