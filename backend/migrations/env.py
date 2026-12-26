import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# Make the repository root importable so `backend.app.models` resolves.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.app.core.db_urls import (  # noqa: E402
    validate_migration_target_url,
    validate_production_migration_target,
    validate_test_database_urls,
    verify_disposable_test_database_marker,
)
from backend.app.models import Base  # noqa: E402,F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target = os.environ.get("MIGRATION_TARGET")
if target == "development":
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        raise RuntimeError("DATABASE_URL is required for development migrations")
    # Fail closed on malformed targets, non-PostgreSQL URLs, connection
    # overrides, and protected database names.
    validate_migration_target_url(db_url)
elif target == "test":
    db_url = os.environ.get("TEST_DATABASE_URL")
    validated_test_url = validate_test_database_urls(os.environ.get("DATABASE_URL"), db_url)
    verify_disposable_test_database_marker(
        validated_test_url, os.environ.get("TWIGGY_PG_TEST_VERIFICATION_TOKEN")
    )
    db_url = validated_test_url.render_as_string(hide_password=False)
elif target == "production":
    db_url = validate_production_migration_target(
        os.environ.get("APP_ENV"), os.environ.get("DATABASE_URL")
    ).render_as_string(hide_password=False)
else:
    raise RuntimeError(
        "MIGRATION_TARGET must be explicitly set to development, test, or production"
    )
if target != "production":
    if not db_url:
        raise RuntimeError(f"DATABASE_URL is required for {target} migrations")
config.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
