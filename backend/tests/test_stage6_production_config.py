"""Unit tests for production configuration validation (no database access)."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from backend.app.core.config import Settings
from backend.app.core.db_urls import (
    DatabaseConfigurationError,
    validate_migration_target_url,
    validate_production_database_target,
)

_VALID_DB = "postgresql+psycopg2://app:pw@db.example.invalid:5432/twiggy_live"
_VALID_SECRET = "tok-" + "a" * 40
_VALID_RATE = "rlm-" + "b" * 40
_VALID_KEY = base64.b64encode(b"k" * 32).decode()


def _production_kwargs(**overrides):
    kwargs = {
        "app_env": "production",
        "database_url": _VALID_DB,
        "token_secret": _VALID_SECRET,
        "rate_limit_hmac_secret": _VALID_RATE,
        "genie_token_encryption_key": _VALID_KEY,
        "genie_allowed_origins": "https://app.example.invalid",
        "genie_mcp_url": "http://mcp.example.invalid/mcp",
    }
    kwargs.update(overrides)
    return kwargs


def test_validate_production_database_target_accepts_a_remote_postgres_url():
    url = validate_production_database_target(_VALID_DB)
    assert url.database == "twiggy_live"
    assert url.host == "db.example.invalid"


@pytest.mark.parametrize(
    "bad_url",
    [
        "sqlite:///dev.db",
        "postgresql://app:pw@db.example.invalid:5432/twiggy",
        "postgresql+psycopg2://app:pw@/twiggy_live",
        "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_live",
        "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_genie_test",
        "postgresql+psycopg2://app@db.example.invalid:5432/schedulai",
        "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_genie",
        "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_live?host=evil.example",
        "not-a-url",
    ],
)
def test_validate_production_database_target_rejects_insecure_targets(bad_url):
    with pytest.raises(DatabaseConfigurationError):
        validate_production_database_target(bad_url)


@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_genie_test",
        "postgresql+psycopg2://app@127.0.0.1:5432/schedulai",
        "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_dev",
        "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_genie_audit_verify_0123456789abcdef0123456789abcdef",
        "postgresql+psycopg2://app@db.example.invalid:5432/twiggy_genie",
        "postgresql+psycopg2://app@127.0.0.1:5433/twiggy_genie",
        "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_genie?host=evil",
        "postgresql+psycopg2://app@127.0.0.1:5432/twiggy_genie?options=-csearch_path%3Dpublic",
        "sqlite:///dev.db",
    ],
)
def test_validate_migration_target_url_fails_closed_for_unsafe_development_targets(bad_url):
    with pytest.raises(DatabaseConfigurationError):
        validate_migration_target_url(bad_url)


def test_validate_migration_target_url_accepts_only_the_exact_local_development_target():
    for host in ("127.0.0.1", "localhost", "[::1]"):
        url = validate_migration_target_url(f"postgresql+psycopg2://app@{host}:5432/twiggy_genie")
        assert url.database == "twiggy_genie"
        assert url.port == 5432


def test_production_settings_require_genie_mcp_url():
    kwargs = _production_kwargs()
    kwargs.pop("genie_mcp_url")
    with pytest.raises(ValidationError, match="GENIE_MCP_URL"):
        Settings(_env_file=None, **kwargs)
    cfg = Settings(_env_file=None, **_production_kwargs())
    assert cfg.genie_mcp_url == "http://mcp.example.invalid/mcp"


def test_production_settings_reject_a_sqlite_database_url():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **_production_kwargs(database_url="sqlite:///dev.db"))
