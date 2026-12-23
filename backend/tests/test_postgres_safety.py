import pytest
from sqlalchemy.engine import make_url

from backend.app.core.db_urls import (
    DatabaseConfigurationError,
    validate_production_migration_target,
    validate_test_database_urls,
)

DEV = "postgresql+psycopg2://user@127.0.0.1:5432/twiggy_genie"
TEST = "postgresql+psycopg2://user@127.0.0.1:5432/twiggy_genie_test"


def test_test_url_is_validated_and_normalized():
    assert make_url(validate_test_database_urls(DEV, TEST)).database == "twiggy_genie_test"


@pytest.mark.parametrize(
    "test_url",
    [
        "postgresql+psycopg2://user@localhost:5432/twiggy_genie_test",
        "postgresql+psycopg2://user@127.0.0.1:5432/twiggy_genie_test",
        "postgresql+psycopg2://user@[::1]:5432/twiggy_genie_test",
    ],
)
def test_local_loopback_test_hosts_are_accepted(test_url):
    assert make_url(validate_test_database_urls(DEV, test_url)).database == "twiggy_genie_test"


@pytest.mark.parametrize(
    "dev,test",
    [
        (None, TEST),
        ("sqlite:///dev.db", TEST),
        (DEV, None),
        (DEV, "postgresql+psycopg2:///twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://localhost:70000/twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://localhost:5433/twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://localhost:5432/other"),
        (DEV, "postgresql+psycopg2://db.example.invalid:5432/twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://203.0.113.9:5432/twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://[2001:db8::9]:5432/twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://127.0.0.1:5432/twiggy_genie"),
        (DEV, "postgresql+psycopg2://127.0.0.1/twiggy_genie_test"),
        (
            "postgresql+psycopg2://user@127.0.0.1:5432/twiggy_genie_test",
            "postgresql+psycopg2://user@localhost:5432/twiggy_genie_test",
        ),
    ],
)
def test_invalid_or_same_database_targets_are_rejected(dev, test):
    with pytest.raises(DatabaseConfigurationError):
        validate_test_database_urls(dev, test)


def test_database_selection_ignores_test_url(monkeypatch):
    from backend.app.core.config import Settings

    monkeypatch.setenv("DATABASE_URL", DEV)
    monkeypatch.setenv("TEST_DATABASE_URL", TEST)
    config = Settings(_env_file=None)
    assert config.database_url == DEV
    assert config.test_database_url == TEST


def test_production_migration_target_requires_production_and_remote_postgres():
    url = validate_production_migration_target(
        "production", "postgresql+psycopg2://app:secret@db.example.invalid:5432/twiggy_live"
    )
    assert url.database == "twiggy_live"
    with pytest.raises(DatabaseConfigurationError, match="APP_ENV=production"):
        validate_production_migration_target(
            "development", "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_live"
        )
    with pytest.raises(DatabaseConfigurationError, match="loopback"):
        validate_production_migration_target(
            "production", "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_live"
        )
    with pytest.raises(DatabaseConfigurationError, match="test database"):
        validate_production_migration_target(
            "production",
            "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_genie_test",
        )
