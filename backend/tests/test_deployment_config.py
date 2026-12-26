import base64
import tomllib
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.requests import Request

from backend.app.api import routes
from backend.app.core.config import Settings, settings

REPO_ROOT = Path(__file__).resolve().parents[2]
_VALID_TOKEN_SECRET = "tok-" + "a" * 40
_VALID_RATE_LIMIT_SECRET = "rlm-" + "b" * 40
_VALID_DB_URL = "postgresql+psycopg2://app:not-real@db.example.invalid:5432/twiggy"
_VALID_GENIE_KEY = base64.b64encode(b"k" * 32).decode("ascii")
_VALID_GENIE_ORIGIN = "https://app.example.invalid"
_VALID_GENIE_MCP_URL = "http://mcp.example.invalid/mcp"


def _make_request(
    peer: str | None = "127.0.0.1",
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
) -> Request:
    header_items = headers.items() if isinstance(headers, dict) else headers or []
    scope: dict[str, object] = {
        "type": "http",
        "headers": [
            (key.lower().encode("latin-1"), value.encode("latin-1")) for key, value in header_items
        ],
    }
    if peer is not None:
        scope["client"] = (peer, 50000)
    return Request(scope)


def test_production_entrypoint_resolves_to_fastapi_app():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["requires-python"] == ">=3.12,<3.13"
    assert "tool.vercel" not in pyproject
    from backend.app.main import app

    assert isinstance(app, FastAPI)
    route_paths = set(app.openapi()["paths"])
    assert {"/health/live", "/health/ready", "/api/eval/token"}.issubset(route_paths)


def test_dockerfile_uses_single_uvicorn_worker_and_builds_frontend():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "npm ci" in dockerfile
    assert "npm run build" in dockerfile
    assert "uv sync --frozen --no-dev --no-install-project" in dockerfile
    assert "--workers 1" in dockerfile
    assert "APP_ENV=production" in dockerfile
    assert "exec /opt/venv/bin/uvicorn backend.app.main:app" in dockerfile
    assert "frontend/dist" in dockerfile


def test_dockerignore_excludes_secrets_and_local_artifacts():
    ignored = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    for entry in (".env", ".env.*", ".git", ".venv", "node_modules", "frontend/dist"):
        assert entry in ignored
    assert "!frontend/dist" not in ignored


def test_frontend_routes_do_not_intercept_backend_paths(tmp_path, monkeypatch):
    from backend.app import main

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<main>frontend-shell</main>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("window.ready = true", encoding="utf-8")
    monkeypatch.setattr(main, "FRONTEND_DIST", dist)

    with TestClient(main.app) as client:
        page = client.get("/")
        asset = client.get("/assets/app.js")
        client_route = client.get("/conversation/abc")
        assert page.status_code == 200 and "frontend-shell" in page.text
        assert asset.status_code == 200 and asset.text == "window.ready = true"
        assert client_route.status_code == 200 and "frontend-shell" in client_route.text
        assert client.get("/health/live").json() == {"status": "live"}
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").json()["info"]["title"] == "Twiggy Genie API"
        assert client.get("/missing.js").status_code == 404
        assert client.get("/api/no-such-route").text != page.text
        assert client.get("/api/genie/session").status_code == 401
        assert client.get("/health/no-such-route").text != page.text
        assert client.get("/mcp").status_code == 401
        assert client.get("/mcp/smoke").status_code == 401


def test_settings_defaults_allow_local_development():
    cfg = Settings(_env_file=None)
    assert cfg.app_env == "development"
    assert cfg.vercel_env is None
    assert cfg.trusted_proxy_provider == "none"
    assert cfg.is_deployed is False
    assert cfg.genie_token_encryption_key is None
    assert cfg.genie_cookie_secure is True
    assert cfg.genie_session_ttl_hours == 24
    assert cfg.genie_session_idle_timeout_minutes == 120
    assert "http://localhost:5173" in cfg.genie_allowed_origin_list


def test_production_settings_fail_closed_when_required_runtime_values_are_missing():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_env="production")


def test_docker_runtime_declares_production_mode_by_default():
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile.split("FROM python:3.12-slim AS runtime", maxsplit=1)[1]
    env_block = runtime.split("\nRUN ", maxsplit=1)[0]
    assert "APP_ENV=production" in env_block
    assert "APP_ENV=development" not in env_block


def test_settings_rejects_unknown_trusted_proxy_provider():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, trusted_proxy_provider="cloudflare")


def test_settings_accepts_render_trusted_proxy_provider():
    cfg = Settings(
        _env_file=None,
        trusted_proxy_provider="render",
        trusted_proxy_peer_ips="10.0.0.5, 10.0.0.6",
    )
    assert cfg.trusted_proxy_provider == "render"
    assert cfg.trusted_proxy_peer_ip_list == ["10.0.0.5", "10.0.0.6"]


@pytest.mark.parametrize("peers", ["", "10.0.0.0/24", "10.0.0.5,10.0.0.5", "bad-ip"])
def test_settings_rejects_unverified_render_proxy_peers(peers):
    with pytest.raises(ValidationError, match="TRUSTED_PROXY_PEER_IPS"):
        Settings(_env_file=None, trusted_proxy_provider="render", trusted_proxy_peer_ips=peers)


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
        genie_token_encryption_key=_VALID_GENIE_KEY,
        genie_allowed_origins=_VALID_GENIE_ORIGIN,
        genie_mcp_url=_VALID_GENIE_MCP_URL,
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
        "genie_token_encryption_key": _VALID_GENIE_KEY,
        "genie_allowed_origins": _VALID_GENIE_ORIGIN,
        "genie_mcp_url": _VALID_GENIE_MCP_URL,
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
            genie_token_encryption_key=_VALID_GENIE_KEY,
            genie_allowed_origins=_VALID_GENIE_ORIGIN,
        )

    default_url = "postgresql+psycopg2://user:password@localhost:5432/twiggy_genie"
    with pytest.raises(ValidationError, match="DATABASE_URL") as exc_info:
        Settings(
            _env_file=None,
            app_env="production",
            database_url=default_url,
            token_secret=_VALID_TOKEN_SECRET,
            rate_limit_hmac_secret=_VALID_RATE_LIMIT_SECRET,
            genie_token_encryption_key=_VALID_GENIE_KEY,
            genie_allowed_origins=_VALID_GENIE_ORIGIN,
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


def test_client_key_render_mode_requires_configured_peer_and_public_ingress_headers(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_provider", "render")
    monkeypatch.setattr(settings, "trusted_proxy_peer_ips", "10.0.0.5")

    # Exact trusted peer, Cloudflare marker, and its single client-IP header are all required.
    headers = [
        ("CF-Ray", "a1b2c3d4e5f6-SIN"),
        ("CF-Connecting-IP", "203.0.113.20"),
        ("X-Forwarded-For", "198.51.100.10, 203.0.113.99"),
    ]
    assert routes._client_key(_make_request(peer="10.0.0.5", headers=headers)) == "203.0.113.20"

    # Caller-controlled XFF, including multiple hops, never chooses identity.
    xff_only = [
        ("CF-Ray", "a1b2c3d4e5f6-SIN"),
        ("X-Forwarded-For", "203.0.113.1, 203.0.113.2, 203.0.113.3"),
    ]
    assert routes._client_key(_make_request(peer="10.0.0.5", headers=xff_only)) == "10.0.0.5"

    # A direct public client cannot claim ingress by supplying both Cloudflare headers.
    assert routes._client_key(_make_request(peer="8.8.8.8", headers=headers)) == "8.8.8.8"


@pytest.mark.parametrize(
    "header_items",
    [
        [("CF-Ray", "a1b2c3d4e5f6-SIN")],
        [("CF-Ray", "a1b2c3d4e5f6-SIN"), ("CF-Connecting-IP", "not-an-ip")],
        [("CF-Ray", "a1b2c3d4e5f6-SIN"), ("CF-Connecting-IP", "203.0.113.1, 203.0.113.2")],
        [("CF-Ray", "a1b2c3d4e5f6-SIN"), ("CF-Connecting-IP", " 203.0.113.1")],
        [
            ("CF-Ray", "a1b2c3d4e5f6-SIN"),
            ("CF-Connecting-IP", "203.0.113.1"),
            ("CF-Connecting-IP", "203.0.113.2"),
        ],
        [("CF-Connecting-IP", "203.0.113.1")],
        [("CF-Ray", " "), ("CF-Connecting-IP", "203.0.113.1")],
        [("CF-Ray", "ray-one, ray-two"), ("CF-Connecting-IP", "203.0.113.1")],
        [
            ("CF-Ray", "a1b2c3d4e5f6-SIN"),
            ("CF-Ray", "b1b2c3d4e5f6-SIN"),
            ("CF-Connecting-IP", "203.0.113.1"),
        ],
    ],
)
def test_client_key_render_mode_rejects_missing_or_invalid_ingress_headers(
    monkeypatch, header_items
):
    monkeypatch.setattr(settings, "trusted_proxy_provider", "render")
    monkeypatch.setattr(settings, "trusted_proxy_peer_ips", "10.0.0.5")
    assert routes._client_key(_make_request(peer="10.0.0.5", headers=header_items)) == "10.0.0.5"


def test_client_key_render_mode_does_not_trust_private_network_peer(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_provider", "render")
    monkeypatch.setattr(settings, "trusted_proxy_peer_ips", "10.0.0.5")
    # Render private-network callers bypass Cloudflare and may fabricate both headers.
    headers = [
        ("CF-Ray", "a1b2c3d4e5f6-SIN"),
        ("CF-Connecting-IP", "203.0.113.22"),
    ]
    assert routes._client_key(_make_request(peer="10.0.0.9", headers=headers)) == "10.0.0.9"


def test_client_key_render_mode_uses_independent_cf_connecting_identities(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_provider", "render")
    monkeypatch.setattr(settings, "trusted_proxy_peer_ips", "10.0.0.5")
    common = [("CF-Ray", "a1b2c3d4e5f6-SIN")]
    first = routes._client_key(
        _make_request(
            peer="10.0.0.5",
            headers=common + [("CF-Connecting-IP", "203.0.113.21")],
        )
    )
    second = routes._client_key(
        _make_request(
            peer="10.0.0.5",
            headers=common + [("CF-Connecting-IP", "203.0.113.22")],
        )
    )
    assert first == "203.0.113.21"
    assert second == "203.0.113.22"
    assert first != second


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


def test_mcp_transport_security_allows_loopback_wildcard_ports():
    defaults = Settings(_env_file=None)
    assert defaults.mcp_allowed_host_list == ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    assert "http://127.0.0.1:*" in defaults.mcp_allowed_origin_list
    assert "https://localhost:*" in defaults.mcp_allowed_origin_list

    explicit_local = Settings(
        _env_file=None,
        mcp_allowed_hosts="localhost:8000,127.0.0.1:8000,[::1]:8000",
        mcp_allowed_origins="http://localhost:8000,http://127.0.0.1:8000,http://[::1]:8000",
    )
    assert explicit_local.mcp_allowed_host_list == [
        "localhost:8000",
        "127.0.0.1:8000",
        "[::1]:8000",
    ]
    assert explicit_local.mcp_allowed_origin_list == [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://[::1]:8000",
    ]


def test_mcp_transport_security_accepts_explicit_production_hosts_and_origins():
    cfg = Settings(
        _env_file=None,
        app_env="production",
        database_url=_VALID_DB_URL,
        token_secret=_VALID_TOKEN_SECRET,
        rate_limit_hmac_secret=_VALID_RATE_LIMIT_SECRET,
        mcp_allowed_hosts="mcp.twiggy.example.com,mcp.twiggy.example.com:443,[2001:db8::10]:443",
        mcp_allowed_origins="https://app.twiggy.example.com,https://app.twiggy.example.com:443",
        genie_token_encryption_key=_VALID_GENIE_KEY,
        genie_allowed_origins=_VALID_GENIE_ORIGIN,
        genie_mcp_url=_VALID_GENIE_MCP_URL,
    )
    assert cfg.is_deployed is True
    assert cfg.mcp_allowed_host_list == [
        "mcp.twiggy.example.com",
        "mcp.twiggy.example.com:443",
        "[2001:db8::10]:443",
    ]
    assert cfg.mcp_allowed_origin_list == [
        "https://app.twiggy.example.com",
        "https://app.twiggy.example.com:443",
    ]


@pytest.mark.parametrize(
    "hosts, origins",
    [
        ("api.example.com:*", ""),
        ("[2001:db8::1]:*", ""),
        ("*.example.com", ""),
        ("*", ""),
        ("*:*", ""),
        ("mcp.twiggy.example.com:*", ""),
        ("", "https://app.example.com:*"),
        ("", "http://api.example.com:*"),
        ("", "https://*.example.com"),
        ("", "https://*"),
        ("", "*"),
        ("", "http://*"),
        ("", "https://app.example.com/path"),
        ("", "ftp://app.example.com"),
    ],
)
def test_mcp_transport_security_rejects_non_loopback_wildcards_and_invalid_entries(hosts, origins):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, mcp_allowed_hosts=hosts, mcp_allowed_origins=origins)


def test_mcp_transport_security_builder_enables_dns_rebinding_protection():
    from backend.app.mcp_server.server import build_transport_security

    security = build_transport_security()
    assert security.enable_dns_rebinding_protection is True
    assert security.validate_host is True
    assert security.validate_origin is True


def test_genie_settings_require_valid_key_cookie_and_origins_in_deployment():
    base = {
        "app_env": "production",
        "database_url": _VALID_DB_URL,
        "token_secret": _VALID_TOKEN_SECRET,
        "rate_limit_hmac_secret": _VALID_RATE_LIMIT_SECRET,
        "genie_token_encryption_key": _VALID_GENIE_KEY,
        "genie_allowed_origins": _VALID_GENIE_ORIGIN,
    }
    with pytest.raises(ValidationError, match="GENIE_TOKEN_ENCRYPTION_KEY") as exc_info:
        Settings(_env_file=None, **{**base, "genie_token_encryption_key": None})
    assert _VALID_DB_URL not in str(exc_info.value)
    for bad_key in ("not-base64", base64.b64encode(b"short").decode("ascii")):
        with pytest.raises(ValidationError, match="GENIE_TOKEN_ENCRYPTION_KEY") as exc_info:
            Settings(_env_file=None, **{**base, "genie_token_encryption_key": bad_key})
        assert bad_key not in str(exc_info.value)
    with pytest.raises(ValidationError, match="GENIE_COOKIE_SECURE"):
        Settings(_env_file=None, **{**base, "genie_cookie_secure": False})
    with pytest.raises(ValidationError, match="GENIE_ALLOWED_ORIGINS"):
        Settings(_env_file=None, **{**base, "genie_allowed_origins": "http://localhost:5173"})
    with pytest.raises(ValidationError, match="GENIE_ALLOWED_ORIGINS"):
        Settings(_env_file=None, **{**base, "genie_allowed_origins": "https://*.example.com"})


def test_genie_settings_accept_explicit_production_origin_and_dev_overrides():
    production = Settings(
        _env_file=None,
        app_env="production",
        database_url=_VALID_DB_URL,
        token_secret=_VALID_TOKEN_SECRET,
        rate_limit_hmac_secret=_VALID_RATE_LIMIT_SECRET,
        genie_token_encryption_key=_VALID_GENIE_KEY,
        genie_allowed_origins="https://genie.example.invalid",
        genie_mcp_url=_VALID_GENIE_MCP_URL,
    )
    assert production.genie_allowed_origin_list == ["https://genie.example.invalid"]
    development = Settings(
        _env_file=None,
        genie_cookie_secure=False,
        genie_allowed_origins="http://localhost:5173,http://testserver",
        genie_session_ttl_hours=12,
        genie_session_idle_timeout_minutes=30,
    )
    assert development.genie_cookie_secure is False
    assert development.genie_session_ttl_hours == 12
    assert development.genie_session_idle_timeout_minutes == 30
    with pytest.raises(ValidationError, match="GENIE_ALLOWED_ORIGINS"):
        Settings(_env_file=None, genie_allowed_origins="http://localhost:5173,*")
    with pytest.raises(ValidationError, match="GENIE_SESSION_IDLE_TIMEOUT_MINUTES"):
        Settings(_env_file=None, genie_session_ttl_hours=1, genie_session_idle_timeout_minutes=61)
