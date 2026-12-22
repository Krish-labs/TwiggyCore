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

    @property
    def is_deployed(self) -> bool:
        return (
            self.app_env.strip().casefold() == "production"
            or (self.vercel_env or "").strip().casefold() in _DEPLOYED_VERCEL_ENVS
        )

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
