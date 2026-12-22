from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str = "postgresql+psycopg2://user:password@localhost:5432/twiggy_genie"
    test_database_url: str | None = None
    token_secret: str = "replace-with-a-long-random-secret"
    token_lifetime_hours: int = 24
    eval_token_lifetime_hours: int = 168
    rate_limit_hmac_secret: str = "replace-with-a-different-long-random-secret"
    eval_rate_limit: int = 120
    auth_rate_limit: int = 30
    rate_limit_window_seconds: int = 60


settings = Settings()
