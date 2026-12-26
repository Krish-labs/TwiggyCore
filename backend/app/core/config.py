import base64
import binascii
import ipaddress
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.app.core.db_urls import DatabaseConfigurationError, validate_production_database_target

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
_DEFAULT_GENIE_ALLOWED_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:8000,http://127.0.0.1:8000,http://testserver"
)
_GENIE_KEY_BYTES = 32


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
    trusted_proxy_provider: Literal["none", "vercel", "render"] = "none"
    # Exact socket peer IPs for verified Render public-ingress proxies. A private
    # Render network address is not itself sufficient because internal services
    # bypass Cloudflare and can supply arbitrary forwarded headers.
    trusted_proxy_peer_ips: str = ""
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
    genie_token_encryption_key: str | None = None
    genie_session_ttl_hours: int = 24
    genie_session_idle_timeout_minutes: int = 120
    genie_cookie_secure: bool = True
    genie_allowed_origins: str = _DEFAULT_GENIE_ALLOWED_ORIGINS
    # Genie agent (Phase 3). Provider defaults to "unconfigured" so no paid
    # provider is ever selected implicitly. Set GENIE_LLM_PROVIDER explicitly.
    genie_llm_provider: str = "unconfigured"
    genie_llm_model: str | None = None
    genie_llm_api_key: str | None = None
    genie_llm_base_url: str | None = None
    genie_llm_timeout_seconds: float = 30.0
    genie_mcp_url: str | None = None
    genie_mcp_timeout_seconds: float = 30.0
    genie_max_tool_calls_per_turn: int = 8
    genie_max_identical_tool_attempts: int = 2
    genie_max_consecutive_tool_failures: int = 3
    genie_max_model_calls_per_turn: int = 6
    genie_history_message_limit: int = 20
    genie_history_char_limit: int = 8000
    genie_max_user_message_chars: int = 4000

    @field_validator("genie_token_encryption_key", mode="before")
    @classmethod
    def validate_genie_key_presence(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("GENIE_TOKEN_ENCRYPTION_KEY must be a base64-encoded 32-byte key")
        stripped = value.strip()
        if not stripped:
            return None
        try:
            decoded = base64.b64decode(stripped, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(
                "GENIE_TOKEN_ENCRYPTION_KEY must be a base64-encoded 32-byte key"
            ) from None
        if len(decoded) != _GENIE_KEY_BYTES:
            raise ValueError("GENIE_TOKEN_ENCRYPTION_KEY must be a base64-encoded 32-byte key")
        return stripped

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        return _parse_csv(self.mcp_allowed_hosts)

    @property
    def mcp_allowed_origin_list(self) -> list[str]:
        return _parse_csv(self.mcp_allowed_origins)

    @property
    def genie_allowed_origin_list(self) -> list[str]:
        return _parse_csv(self.genie_allowed_origins)

    @property
    def trusted_proxy_peer_ip_list(self) -> list[str]:
        return _parse_csv(self.trusted_proxy_peer_ips)

    @model_validator(mode="after")
    def validate_genie_agent_settings(self):
        for name in (
            "genie_llm_timeout_seconds",
            "genie_mcp_timeout_seconds",
            "genie_max_tool_calls_per_turn",
            "genie_max_identical_tool_attempts",
            "genie_max_consecutive_tool_failures",
            "genie_max_model_calls_per_turn",
            "genie_history_message_limit",
            "genie_history_char_limit",
            "genie_max_user_message_chars",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name.upper()} must be positive")
        return self

    @model_validator(mode="after")
    def validate_genie_settings(self):
        if self.genie_session_ttl_hours <= 0:
            raise ValueError("GENIE_SESSION_TTL_HOURS must be positive")
        idle_limit = self.genie_session_ttl_hours * 60
        if (
            self.genie_session_idle_timeout_minutes <= 0
            or self.genie_session_idle_timeout_minutes > idle_limit
        ):
            raise ValueError(
                "GENIE_SESSION_IDLE_TIMEOUT_MINUTES must be positive and no greater than "
                "the absolute session TTL"
            )
        origins = self.genie_allowed_origin_list
        if not origins:
            raise ValueError("GENIE_ALLOWED_ORIGINS must contain at least one origin")
        for origin in origins:
            scheme, separator, host_port = origin.partition("://")
            if (
                not separator
                or scheme.casefold() not in {"http", "https"}
                or not host_port
                or "*" in origin
                or any(char in host_port for char in ("/", "?", "#", "@"))
            ):
                raise ValueError(
                    "GENIE_ALLOWED_ORIGINS entries must be exact http(s) scheme://host[:port] "
                    "origins"
                )
        if self.is_deployed:
            if not self.genie_cookie_secure:
                raise ValueError(
                    "GENIE_COOKIE_SECURE must be true in production/preview environments"
                )
            if not self.genie_token_encryption_key:
                raise ValueError(
                    "GENIE_TOKEN_ENCRYPTION_KEY is required in production/preview environments"
                )
            for origin in origins:
                _, _, host_port = origin.partition("://")
                host = _host_only(host_port)
                if _is_loopback_host(host) or host.casefold() == "testserver":
                    raise ValueError(
                        "GENIE_ALLOWED_ORIGINS must use exact non-loopback origins in "
                        "production/preview environments"
                    )
        return self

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
    def validate_trusted_proxy_settings(self):
        if self.trusted_proxy_provider != "render":
            return self
        peers = _parse_csv(self.trusted_proxy_peer_ips)
        if not peers:
            raise ValueError(
                "TRUSTED_PROXY_PEER_IPS must contain exact verified Render public-ingress peer IPs"
            )
        normalized: set[str] = set()
        for peer in peers:
            try:
                address = ipaddress.ip_address(peer)
            except ValueError:
                raise ValueError(
                    "TRUSTED_PROXY_PEER_IPS entries must be exact IP addresses"
                ) from None
            if (
                not address.is_private
                or address.is_loopback
                or address.is_link_local
                or address.is_multicast
                or address.is_reserved
                or address.is_unspecified
            ):
                raise ValueError(
                    "TRUSTED_PROXY_PEER_IPS entries must be non-loopback private IP addresses"
                )
            normalized.add(str(address))
        if len(normalized) != len(peers):
            raise ValueError("TRUSTED_PROXY_PEER_IPS must not contain duplicate addresses")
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
        try:
            validate_production_database_target(self.database_url)
        except DatabaseConfigurationError as exc:
            raise ValueError(str(exc)) from None
        if not (self.genie_mcp_url or "").strip():
            raise ValueError("GENIE_MCP_URL is required in production/preview environments")
        return self


settings = Settings()
