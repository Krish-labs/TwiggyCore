import importlib
import tomllib
from pathlib import Path

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from starlette.requests import Request

from backend.app.api import routes
from backend.app.core.config import Settings, settings

REPO_ROOT = Path(__file__).resolve().parents[2]
_VALID_TOKEN_SECRET = "tok-" + "a" * 40
_VALID_RATE_LIMIT_SECRET = "rlm-" + "b" * 40
_VALID_DB_URL = "postgresql+psycopg2://app:not-real@db.example.invalid:5432/twiggy"


def _make_request(peer: str | None = "127.0.0.1", headers: dict[str, str] | None = None) -> Request:
    scope: dict[str, object] = {
        "type": "http",
        "headers": [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in (headers or {}).items()
        ],
    }
    if peer is not None:
        scope["client"] = (peer, 50000)
    return Request(scope)


def test_pyproject_vercel_entrypoint_resolves_to_fastapi_app():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    entrypoint = pyproject["tool"]["vercel"]["entrypoint"]
    assert entrypoint == "backend.app.main:app"
    module_path, attr_name = entrypoint.split(":", 1)
    target = getattr(importlib.import_module(module_path), attr_name)
    assert isinstance(target, FastAPI)
    route_paths = set(target.openapi()["paths"])
    assert {"/health/live", "/health/ready", "/api/eval/token"}.issubset(route_paths)


def test_vercelignore_excludes_non_runtime_files_and_keeps_entrypoint_files():
    entries = {
        line.strip()
        for line in (REPO_ROOT / ".vercelignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for excluded in (
        ".env",
        ".env.*",
        ".venv/",
        "data/",
        "docs/",
        "backend/tests/",
        "backend/scripts/",
        "backend/migrations/",
        "backend/alembic.ini",
        "backend/requirements.txt",
    ):
        assert excluded in entries
    for kept in ("pyproject.toml", "uv.lock", ".python-version", "backend/", "backend/app/"):
        assert kept not in entries


def test_settings_defaults_allow_local_development():
    cfg = Settings(_env_file=None)
    assert cfg.app_env == "development"
    assert cfg.vercel_env is None
    assert cfg.trusted_proxy_provider == "none"
    assert cfg.is_deployed is False


def test_settings_rejects_unknown_trusted_proxy_provider():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, trusted_proxy_provider="cloudflare")


@pytest.mark.parametrize(
    "env_kwargs",
    [
        {"app_env": "production"},
        {"vercel_env": "production"},
        {"vercel_env": "preview"},
    ],
)
def test_deployed_settings_accept_valid_distinct_secrets_and_db_url(env_kwargs):
    cfg = Settings(
        _env_file=None,
        database_url=_VALID_DB_URL,
        token_secret=_VALID_TOKEN_SECRET,
        rate_limit_hmac_secret=_VALID_RATE_LIMIT_SECRET,
        **env_kwargs,
    )
    assert cfg.is_deployed is True


@pytest.mark.parametrize(
    "env_kwargs",
    [
        {"app_env": "production"},
        {"vercel_env": "production"},
        {"vercel_env": "preview"},
    ],
)
@pytest.mark.parametrize(
    "field_name, bad_value",
    [
        ("token_secret", ""),
        ("token_secret", "   "),
        ("token_secret", "replace-with-a-long-random-secret"),
        ("token_secret", "replace-with-a-random-secret-of-at-least-32-bytes"),
        ("token_secret", "REPLACE-WITH-anything-long-enough-to-pass-length"),
        ("token_secret", "short-secret-value"),
        ("rate_limit_hmac_secret", ""),
        ("rate_limit_hmac_secret", "replace-with-a-different-long-random-secret"),
        ("rate_limit_hmac_secret", "replace-with-a-different-random-secret-of-at-least-32-bytes"),
        ("rate_limit_hmac_secret", "short-hmac-secret"),
    ],
)
def test_deployed_settings_reject_placeholder_or_short_secrets_without_leaking(
    env_kwargs, field_name, bad_value
):
    kwargs = {
        "database_url": _VALID_DB_URL,
        "token_secret": _VALID_TOKEN_SECRET,
        "rate_limit_hmac_secret": _VALID_RATE_LIMIT_SECRET,
        **env_kwargs,
    }
    kwargs[field_name] = bad_value
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, **kwargs)
    message = str(exc_info.value)
    assert field_name.upper() in message
    assert _VALID_DB_URL not in message
    if bad_value.strip():
        assert bad_value not in message


def test_deployed_settings_reject_identical_secrets_and_default_database_url():
    with pytest.raises(ValidationError, match="TOKEN_SECRET and RATE_LIMIT_HMAC_SECRET"):
        Settings(
            _env_file=None,
            app_env="production",
            database_url=_VALID_DB_URL,
            token_secret=_VALID_TOKEN_SECRET,
            rate_limit_hmac_secret=_VALID_TOKEN_SECRET,
        )

    default_url = "postgresql+psycopg2://user:password@localhost:5432/twiggy_genie"
    with pytest.raises(ValidationError, match="DATABASE_URL") as exc_info:
        Settings(
            _env_file=None,
            app_env="production",
            database_url=default_url,
            token_secret=_VALID_TOKEN_SECRET,
            rate_limit_hmac_secret=_VALID_RATE_LIMIT_SECRET,
        )
    assert default_url not in str(exc_info.value)


def test_client_key_ignores_all_forwarded_headers_by_default(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_provider", "none")
    request = _make_request(
        peer="198.51.100.10",
        headers={
            "X-Forwarded-For": "203.0.113.1",
            "X-Vercel-Forwarded-For": "203.0.113.2",
            "X-Real-IP": "203.0.113.3",
        },
    )
    assert routes._client_key(request) == "198.51.100.10"
    assert routes._client_key(_make_request(peer=None, headers={"X-Real-IP": "203.0.113.3"})) == (
        "unknown"
    )


def test_client_key_vercel_mode_uses_trusted_headers_and_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_provider", "vercel")

    # Prefers X-Vercel-Forwarded-For over X-Real-IP and X-Forwarded-For.
    assert (
        routes._client_key(
            _make_request(
                peer="10.0.0.1",
                headers={
                    "X-Forwarded-For": "203.0.113.1",
                    "X-Vercel-Forwarded-For": "203.0.113.2",
                    "X-Real-IP": "203.0.113.3",
                },
            )
        )
        == "203.0.113.2"
    )

    # Normalizes IPv6 addresses.
    assert (
        routes._client_key(
            _make_request(
                peer="10.0.0.1",
                headers={"X-Vercel-Forwarded-For": "2001:0db8::0001"},
            )
        )
        == "2001:db8::1"
    )

    # Uses rightmost entry if multiple comma-separated IPs appear.
    assert (
        routes._client_key(
            _make_request(
                peer="10.0.0.1",
                headers={"X-Vercel-Forwarded-For": "203.0.113.9, 198.51.100.7"},
            )
        )
        == "198.51.100.7"
    )

    # Falls back to X-Real-IP only when X-Vercel-Forwarded-For is absent.
    assert (
        routes._client_key(
            _make_request(
                peer="10.0.0.1",
                headers={"X-Forwarded-For": "203.0.113.1", "X-Real-IP": "203.0.113.3"},
            )
        )
        == "203.0.113.3"
    )

    # Ignores X-Forwarded-For on its own.
    assert (
        routes._client_key(
            _make_request(peer="10.0.0.1", headers={"X-Forwarded-For": "203.0.113.1"})
        )
        == "10.0.0.1"
    )

    # Falls back to peer IP if X-Vercel-Forwarded-For is malformed or empty.
    assert (
        routes._client_key(
            _make_request(
                peer="10.0.0.1",
                headers={
                    "X-Vercel-Forwarded-For": "not-an-ip",
                    "X-Real-IP": "203.0.113.3",
                },
            )
        )
        == "10.0.0.1"
    )
    assert (
        routes._client_key(_make_request(peer="10.0.0.1", headers={"X-Vercel-Forwarded-For": ""}))
        == "10.0.0.1"
    )


@pytest.mark.postgres
def test_http_rate_limit_ignores_vercel_headers_by_default_and_uses_them_in_vercel_mode(
    postgres_client, monkeypatch
):
    monkeypatch.setattr(settings, "eval_rate_limit", 1)
    payload = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}

    # Default mode ignores X-Vercel-Forwarded-For and X-Real-IP.
    monkeypatch.setattr(settings, "trusted_proxy_provider", "none")
    assert (
        postgres_client.post(
            "/api/eval/token",
            json=payload,
            headers={"X-Vercel-Forwarded-For": "203.0.113.10", "X-Real-IP": "203.0.113.11"},
        ).status_code
        == 200
    )
    assert (
        postgres_client.post(
            "/api/eval/token",
            json=payload,
            headers={"X-Vercel-Forwarded-For": "203.0.113.12", "X-Real-IP": "203.0.113.13"},
        ).status_code
        == 429
    )

    # Vercel mode buckets by X-Vercel-Forwarded-For.
    monkeypatch.setattr(settings, "trusted_proxy_provider", "vercel")
    assert (
        postgres_client.post(
            "/api/eval/token",
            json=payload,
            headers={"X-Vercel-Forwarded-For": "203.0.113.20"},
        ).status_code
        == 200
    )
    assert (
        postgres_client.post(
            "/api/eval/token",
            json=payload,
            headers={"X-Vercel-Forwarded-For": "203.0.113.20"},
        ).status_code
        == 429
    )
    assert (
        postgres_client.post(
            "/api/eval/token",
            json=payload,
            headers={"X-Vercel-Forwarded-For": "203.0.113.21"},
        ).status_code
        == 200
    )
