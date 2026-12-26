import pytest
from sqlalchemy.engine import make_url

from backend.app.core import db_urls
from backend.app.core.db_urls import (
    DatabaseConfigurationError,
    disposable_test_database_marker,
    is_disposable_test_database_name,
    validate_production_migration_target,
    validate_test_database_urls,
    verify_disposable_test_database_marker,
)

DEV = "postgresql+psycopg2://user@127.0.0.1:1/twiggy_test_sentinel"
TEST_DATABASE_NAME = "twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef"
TEST = f"postgresql+psycopg2://user@127.0.0.1:5432/{TEST_DATABASE_NAME}"


def test_test_url_is_validated_and_normalized():
    assert make_url(validate_test_database_urls(DEV, TEST)).database == TEST_DATABASE_NAME


def test_runner_generates_unique_names_and_nonconnectable_child_sentinel(monkeypatch):
    from backend.scripts.verify_postgres_audit import (
        _prepare_child_environment,
        new_database_name,
        nonconnectable_sentinel_url,
        reserve_nonconnectable_port,
    )

    first = new_database_name()
    second = new_database_name()
    assert first != second
    assert is_disposable_test_database_name(first)
    assert is_disposable_test_database_name(second)

    monkeypatch.setenv("DATABASE_URL", "postgresql://remote/never-use")
    monkeypatch.setenv("GENIE_LLM_API_KEY", "paid-provider-key")
    with reserve_nonconnectable_port() as port:
        sentinel_url = nonconnectable_sentinel_url(port)
        env = _prepare_child_environment(
            TEST,
            "runner-generated-token-0123456789abcdef",
            "local-user",
            sentinel_url,
        )
    assert env["DATABASE_URL"] == sentinel_url
    assert make_url(env["DATABASE_URL"]).port == port
    assert env["TEST_DATABASE_URL"] == TEST
    assert env["PGUSER"] == "local-user"
    assert "GENIE_LLM_API_KEY" not in env
    assert env["MIGRATION_TARGET"] == "test"


def test_disposable_database_name_requires_exact_prefix_and_random_suffix():
    assert is_disposable_test_database_name(TEST_DATABASE_NAME)
    assert not is_disposable_test_database_name("twiggy_genie_test")
    assert not is_disposable_test_database_name("twiggy_genie_audit_verify_short")
    assert not is_disposable_test_database_name(
        "twiggy_genie_audit_verify_0123456789ABCDEF0123456789ABCDEF"
    )


def test_database_marker_is_bound_to_name_and_one_time_token():
    token = "runner-generated-one-time-token-0123456789abcdef"
    marker = disposable_test_database_marker(TEST_DATABASE_NAME, token)
    assert marker.startswith(f"twiggy_genie_audit_verify:v1:{TEST_DATABASE_NAME}:")
    assert token not in marker
    assert marker != disposable_test_database_marker(
        TEST_DATABASE_NAME, "runner-generated-different-token-0123456789abcdef"
    )
    assert marker != disposable_test_database_marker(f"{TEST_DATABASE_NAME[:-1]}0", token)


def test_missing_marker_token_fails_before_any_connection(monkeypatch):
    monkeypatch.setattr(
        db_urls,
        "create_engine",
        lambda *_args, **_kwargs: pytest.fail("marker preflight must not connect without token"),
    )
    with pytest.raises(DatabaseConfigurationError, match="verification token is required"):
        verify_disposable_test_database_marker(make_url(TEST), None)


def test_marker_preflight_checks_local_maintenance_database_only(monkeypatch):
    token = "runner-generated-one-time-token-0123456789abcdef"
    expected_marker = disposable_test_database_marker(TEST_DATABASE_NAME, token)
    observed = {}

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, _statement, params):
            observed["database_name"] = params["database_name"]
            return type(
                "Result",
                (),
                {"one": lambda _self: ("postgres", "127.0.0.1", 5432, expected_marker)},
            )()

    class FakeEngine:
        def connect(self):
            return FakeConnection()

        def dispose(self):
            observed["disposed"] = True

    def fake_create_engine(url, *, connect_args):
        observed["admin_database"] = url.database
        observed["connect_timeout"] = connect_args["connect_timeout"]
        return FakeEngine()

    monkeypatch.setattr(db_urls, "create_engine", fake_create_engine)
    verify_disposable_test_database_marker(make_url(TEST), token)
    assert observed == {
        "database_name": TEST_DATABASE_NAME,
        "admin_database": "postgres",
        "connect_timeout": 3,
        "disposed": True,
    }


def test_marker_preflight_rejects_wrong_token_without_exposing_it(monkeypatch):
    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, *_args):
            return type(
                "Result", (), {"one": lambda _self: ("postgres", "127.0.0.1", 5432, "wrong")}
            )()

    class FakeEngine:
        def connect(self):
            return FakeConnection()

        def dispose(self):
            pass

    monkeypatch.setattr(db_urls, "create_engine", lambda *_args, **_kwargs: FakeEngine())
    with pytest.raises(DatabaseConfigurationError, match="marker did not match"):
        verify_disposable_test_database_marker(
            make_url(TEST), "runner-generated-incorrect-token-0123456789abcdef"
        )


@pytest.mark.parametrize(
    "test_url",
    [
        f"postgresql+psycopg2://user@localhost:5432/{TEST_DATABASE_NAME}",
        f"postgresql+psycopg2://user@127.0.0.1:5432/{TEST_DATABASE_NAME}",
        f"postgresql+psycopg2://user@[::1]:5432/{TEST_DATABASE_NAME}",
    ],
)
def test_local_loopback_test_hosts_are_accepted(test_url):
    assert make_url(validate_test_database_urls(DEV, test_url)).database == TEST_DATABASE_NAME


@pytest.mark.parametrize(
    "dev,test",
    [
        (None, TEST),
        ("sqlite:///dev.db", TEST),
        (DEV, None),
        (DEV, "postgresql+psycopg2:///twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef"),
        (
            DEV,
            "postgresql+psycopg2://localhost:70000/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef",
        ),
        (
            DEV,
            "postgresql+psycopg2://localhost:5433/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef",
        ),
        (DEV, "postgresql+psycopg2://localhost:5432/other"),
        (
            DEV,
            "postgresql+psycopg2://db.example.invalid:5432/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef",
        ),
        (
            DEV,
            "postgresql+psycopg2://203.0.113.9:5432/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef",
        ),
        (
            DEV,
            "postgresql+psycopg2://[2001:db8::9]:5432/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef",
        ),
        (DEV, "postgresql+psycopg2://127.0.0.1:5432/twiggy_genie"),
        (DEV, "postgresql+psycopg2://127.0.0.1:5432/twiggy_genie_test"),
        (DEV, "postgresql+psycopg2://127.0.0.1:5432/schedulai"),
        (DEV, "postgresql+psycopg2://127.0.0.1:5432/twiggy_genie_audit_verify_short"),
        (
            DEV,
            "postgresql+psycopg2://127.0.0.1:5432/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef?host=example.invalid",
        ),
        (TEST, TEST),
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
    with pytest.raises(DatabaseConfigurationError, match="protected database"):
        validate_production_migration_target(
            "production",
            "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_genie_test",
        )
