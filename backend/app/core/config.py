import ipaddress
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DATABASE_URL = "postgresql+psycopg2://user:password@localhost:5432/twiggy_genie"
_DEFAULT_TOKEN_SECRET = "replace-with-a-long-random-secret"
_DEFAULT_RATE_LIMIT_HMAC_SECRET = "replace-with-a-different-long-random-secret"
_MIN_SECRET_LENGTH = 32
_PLACEHOLDER_PREFIX = "replace-with-"
_PLACEHOLDER_TOKEN_SECRETS = frozenset(
    {
        _DEFAULT_TOKEN_SECRET,
        "replace-with-a-random-secret-of-at-least-32-bytes",
    }
)
_PLACEHOLDER_RATE_LIMIT_SECRETS = frozenset(
    {
        _DEFAULT_RATE_LIMIT_HMAC_SECRET,
        "replace-with-a-different-random-secret-of-at-least-32-bytes",
    }
)
_DEPLOYED_VERCEL_ENVS = frozenset({"production", "preview"})
_DEFAULT_MCP_ALLOWED_HOSTS = "127.0.0.1:*,localhost:*,[::1]:*"
_DEFAULT_MCP_ALLOWED_ORIGINS = (
    "http://127.0.0.1:*,http://localhost:*,http://[::1]:*,"
    "https://127.0.0.1:*,https://localhost:*,https://[::1]:*"
)


def _parse_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _host_only(value: str) -> str:
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def _is_loopback_host(host: str) -> bool:
    cleaned = host.strip().strip("[]").casefold()
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _reject_non_loopback_wildcard_port(entry: str, host_port: str, env_name: str) -> None:
    if "*" not in entry:
        return
    loopback_wildcard = (
        host_port.endswith(":*")
        and host_port.count("*") == 1
        and _is_loopback_host(_host_only(host_port))
    )
    if not loopback_wildcard:
        raise ValueError(
            f"{env_name} wildcard ports are only allowed for loopback local development entries"
        )


def _validate_secret(name: str, value: str, placeholders: frozenset[str]) -> str:
    stripped = value.strip()
    lowered = stripped.casefold()
    if (
        not stripped
        or stripped in placeholders
        or lowered in placeholders
        or lowered.startswith(_PLACEHOLDER_PREFIX)
        or len(stripped) < _MIN_SECRET_LENGTH
    ):
        raise ValueError(
            f"{name} must be set to a non-placeholder secret of at least {_MIN_SECRET_LENGTH} "
            "characters in production/preview environments"
        )
    return stripped


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )
    app_env: str = "development"
    vercel_env: str | None = None
    trusted_proxy_provider: Literal["none", "vercel"] = "none"
    database_url: str = _DEFAULT_DATABASE_URL
    test_database_url: str | None = None
    token_secret: str = _DEFAULT_TOKEN_SECRET
    token_lifetime_hours: int = 24
    eval_token_lifetime_hours: int = 168
    rate_limit_hmac_secret: str = _DEFAULT_RATE_LIMIT_HMAC_SECRET
    eval_rate_limit: int = 120
    auth_rate_limit: int = 30
    rate_limit_window_seconds: int = 60
    mcp_allowed_hosts: str = _DEFAULT_MCP_ALLOWED_HOSTS
    mcp_allowed_origins: str = _DEFAULT_MCP_ALLOWED_ORIGINS

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return _parse_csv(self.mcp_allowed_hosts)

    @property
    def mcp_allowed_origin_list(self) -> list[str]:
        return _parse_csv(self.mcp_allowed_origins)

    @property
    def is_deployed(self) -> bool:
        return (
            self.app_env.strip().casefold() == "production"
            or (self.vercel_env or "").strip().casefold() in _DEPLOYED_VERCEL_ENVS
        )

    @model_validator(mode="after")
    def validate_mcp_transport_security(self):
        for host in self.mcp_allowed_host_list:
            if "://" in host or "/" in host or not host.strip():
                raise ValueError("MCP_ALLOWED_HOSTS entries must be host[:port] values")
            _reject_non_loopback_wildcard_port(host, host, "MCP_ALLOWED_HOSTS")
        for origin in self.mcp_allowed_origin_list:
            scheme, separator, host_port = origin.partition("://")
            if (
                not separator
                or scheme.casefold() not in {"http", "https"}
                or not host_port
                or any(char in host_port for char in ("/", "?", "#", "@"))
            ):
                raise ValueError(
                    "MCP_ALLOWED_ORIGINS entries must be http(s) scheme://host[:port] origins"
                )
            _reject_non_loopback_wildcard_port(origin, host_port, "MCP_ALLOWED_ORIGINS")
        return self

    @model_validator(mode="after")
    def validate_deployed_settings(self):
        if not self.is_deployed:
            return self
        token_secret = _validate_secret(
            "TOKEN_SECRET", self.token_secret, _PLACEHOLDER_TOKEN_SECRETS
        )
        rate_limit_secret = _validate_secret(
            "RATE_LIMIT_HMAC_SECRET",
            self.rate_limit_hmac_secret,
            _PLACEHOLDER_RATE_LIMIT_SECRETS,
        )
        if token_secret == rate_limit_secret:
            raise ValueError("TOKEN_SECRET and RATE_LIMIT_HMAC_SECRET must be distinct")
        db_url = self.database_url.strip()
        if not db_url or db_url == _DEFAULT_DATABASE_URL:
            raise ValueError(
                "DATABASE_URL must be set to a non-default PostgreSQL URL in "
                "production/preview environments"
            )
        return self


settings = Settings()
