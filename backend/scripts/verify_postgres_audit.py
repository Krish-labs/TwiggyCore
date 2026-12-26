"""Create, migrate, verify, and test one local disposable approval-audit database."""

from __future__ import annotations

import argparse
import getpass
import ipaddress
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import psycopg2
from psycopg2 import sql
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
HOST = "127.0.0.1"
PORT = 5432
MAINTENANCE_DATABASE = "postgres"
DATABASE_PREFIX = "twiggy_genie_audit_verify_"

MIGRATIONS = ROOT / "backend" / "alembic.ini"
PYTEST_CONFIG = ROOT / "pyproject.toml"
POSTGRES_TESTS = ROOT / "backend" / "tests"
MCP_MUTATION_TEST = POSTGRES_TESTS / "test_postgres_mcp.py"


class VerificationError(RuntimeError):
    pass


def new_database_name() -> str:
    return f"{DATABASE_PREFIX}{uuid.uuid4().hex}"


def nonconnectable_sentinel_url(port: int) -> str:
    return URL.create(
        "postgresql+psycopg2",
        username="disabled",
        host=HOST,
        port=port,
        database="twiggy_nonconnectable_sentinel",
    ).render_as_string(hide_password=False)


@contextmanager
def reserve_nonconnectable_port() -> Iterator[int]:
    """Hold a loopback port without listening so any fallback connection is refused."""
    reserved = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        reserved.bind((HOST, 0))
        port = reserved.getsockname()[1]
        if port == PORT:
            raise VerificationError("could not reserve a distinct sentinel port")
        yield port
    finally:
        reserved.close()


def _connection_kwargs(user: str) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "host": HOST,
        "port": PORT,
        "dbname": MAINTENANCE_DATABASE,
        "user": user,
        "connect_timeout": 4,
        "application_name": "twiggy-disposable-audit-verify",
    }
    password = os.environ.get("PGPASSWORD")
    if password:
        kwargs["password"] = password
    return kwargs


def _assert_local_server(connection, *, expected_database: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), inet_server_addr()::text, inet_server_port()")
        database, address, port = cursor.fetchone()
    try:
        actual_address = ipaddress.ip_interface(address).ip
    except (TypeError, ValueError):
        raise VerificationError(
            "PostgreSQL did not report a verifiable local server address"
        ) from None
    if (
        database != expected_database
        or not actual_address.is_loopback
        or actual_address.compressed != HOST
        or port != PORT
    ):
        raise VerificationError("PostgreSQL connection identity did not match local safeguards")


def _make_database_url(user: str, password: str | None, database_name: str) -> str:
    return URL.create(
        "postgresql+psycopg2",
        username=user,
        password=password,
        host=HOST,
        port=PORT,
        database=database_name,
    ).render_as_string(hide_password=False)


def _prepare_child_environment(
    database_url: str, marker_token: str, pg_user: str, sentinel_url: str
) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "DATABASE_URL",
        "TEST_DATABASE_URL",
        "MIGRATION_TARGET",
        "TWIGGY_PG_TEST_VERIFICATION_TOKEN",
        "PGHOST",
        "PGHOSTADDR",
        "PGPORT",
        "PGDATABASE",
        "PGSERVICE",
        "PGSERVICEFILE",
        "GENIE_LLM_API_KEY",
        "GENIE_LLM_BASE_URL",
        "GENIE_MCP_URL",
    ):
        env.pop(key, None)
    env.update(
        {
            "DATABASE_URL": sentinel_url,
            "TEST_DATABASE_URL": database_url,
            "MIGRATION_TARGET": "test",
            "TWIGGY_PG_TEST_VERIFICATION_TOKEN": marker_token,
            "PGHOST": HOST,
            "PGPORT": str(PORT),
            "PGUSER": pg_user,
            "APP_ENV": "development",
            "VERCEL_ENV": "",
            "GENIE_LLM_PROVIDER": "unconfigured",
            "PYTHONPATH": str(ROOT),
        }
    )
    return env


def _run_child(arguments: list[str], *, env: dict[str, str], cwd: str) -> None:
    try:
        subprocess.run(
            arguments,
            cwd=cwd,
            env=env,
            check=True,
            timeout=1800,
        )
    except subprocess.TimeoutExpired:
        raise VerificationError(f"verification command timed out: {arguments[-1]}") from None
    except subprocess.CalledProcessError as exc:
        raise VerificationError(
            f"verification command failed with exit code {exc.returncode}: {arguments[-1]}"
        ) from None


def _run_migration(env: dict[str, str], cwd: str, *arguments: str) -> None:
    _run_child(
        [sys.executable, "-m", "alembic", "-c", str(MIGRATIONS), *arguments],
        env=env,
        cwd=cwd,
    )


def _verify_revision(database_url: str, marker_token: str, expected_revision: str) -> None:
    engine = create_engine(database_url, connect_args={"connect_timeout": 4})
    try:
        with engine.connect() as connection:
            database, address, port, marker = connection.execute(
                text(
                    "SELECT current_database(), inet_server_addr()::text, inet_server_port(), "
                    "(SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                    "WHERE datname = current_database())"
                )
            ).one()
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            _assert_local_identity_values(database, address, port, database_url)
            expected_marker = _marker_for(database, marker_token)
            if marker != expected_marker:
                raise VerificationError("database verification marker did not match")
            if revision != expected_revision:
                raise VerificationError(
                    f"expected Alembic revision {expected_revision}, found {revision}"
                )
            if expected_revision == "0006":
                baseline = connection.execute(
                    text("SELECT to_regclass('public.genie_pending_orders')")
                ).scalar_one()
                audit_table = connection.execute(
                    text("SELECT to_regclass('public.genie_approval_audit')")
                ).scalar_one()
                if baseline is None or audit_table is not None:
                    raise VerificationError("revision 0006 baseline schema did not match")
            elif expected_revision == "0007":
                _verify_audit_schema(engine)
    finally:
        engine.dispose()


def _marker_for(database_name: str, token: str) -> str:
    from backend.app.core.db_urls import disposable_test_database_marker

    return disposable_test_database_marker(database_name, token)


def _assert_local_identity_values(
    database: str, address: str | None, port: int, database_url: str
) -> None:
    from sqlalchemy.engine import make_url

    from backend.app.core.db_urls import is_disposable_test_database_name

    expected = make_url(database_url)
    try:
        actual = ipaddress.ip_interface(address).ip
    except (TypeError, ValueError):
        raise VerificationError("test database did not report a local network address") from None
    if (
        not is_disposable_test_database_name(database)
        or database != expected.database
        or not actual.is_loopback
        or actual.compressed != HOST
        or port != PORT
    ):
        raise VerificationError("test database identity did not match the generated local target")


def _verify_audit_schema(engine) -> None:
    inspector = inspect(engine)
    table_name = "genie_approval_audit"
    if table_name not in inspector.get_table_names():
        raise VerificationError("genie_approval_audit table is missing")

    columns = {column["name"]: column for column in inspector.get_columns(table_name)}
    if set(columns) != {
        "id",
        "user_id",
        "pending_order_id",
        "conversation_id",
        "turn_id",
        "action",
        "outcome",
        "request_id",
        "created_at",
    }:
        raise VerificationError("approval audit columns do not match the model")
    if columns["id"]["type"].__class__.__name__.lower() != "uuid":
        raise VerificationError("approval audit primary key is not UUID")
    if not getattr(columns["created_at"]["type"], "timezone", False):
        raise VerificationError("approval audit created_at is not timezone-aware")
    if inspector.get_pk_constraint(table_name).get("constrained_columns") != ["id"]:
        raise VerificationError("approval audit primary key does not match the model")

    expected_foreign_keys = {
        ("user_id", "users", "id", "RESTRICT"),
        ("pending_order_id", "genie_pending_orders", "id", "RESTRICT"),
        ("conversation_id", "genie_conversations", "id", "RESTRICT"),
        ("turn_id", "genie_turns", "id", "RESTRICT"),
    }
    actual_foreign_keys = set()
    for foreign_key in inspector.get_foreign_keys(table_name):
        local_columns = foreign_key.get("constrained_columns") or []
        remote_columns = foreign_key.get("referred_columns") or []
        if len(local_columns) == len(remote_columns) == 1:
            actual_foreign_keys.add(
                (
                    local_columns[0],
                    foreign_key.get("referred_table"),
                    remote_columns[0],
                    (foreign_key.get("options") or {}).get("ondelete", "").upper(),
                )
            )
    if actual_foreign_keys != expected_foreign_keys:
        raise VerificationError("approval audit foreign keys or RESTRICT actions do not match")

    unique_constraints = inspector.get_unique_constraints(table_name)
    if not any(item.get("column_names") == ["request_id"] for item in unique_constraints):
        raise VerificationError("approval audit request_id unique constraint is missing")
    indexes = {item["name"]: item for item in inspector.get_indexes(table_name)}
    expected_index = indexes.get("ix_genie_approval_audit_pending_created")
    if not expected_index or expected_index.get("column_names") != [
        "pending_order_id",
        "created_at",
    ]:
        raise VerificationError("approval audit pending-order index is missing or incorrect")

    checks = {
        item["name"]: item.get("sqltext", "")
        for item in inspector.get_check_constraints(table_name)
    }
    action_check = checks.get("ck_genie_approval_audit_action", "")
    outcome_check = checks.get("ck_genie_approval_audit_outcome", "")
    if not all(value in action_check for value in ("APPROVE", "HIGH_VALUE_ACK", "REJECT")):
        raise VerificationError("approval audit action check is missing valid actions")
    if not all(
        value in outcome_check
        for value in ("PROCESSING", "PLACED", "REJECTED", "EXPIRED", "OUTCOME_UNKNOWN")
    ):
        raise VerificationError("approval audit outcome check is missing required outcomes")


def _verify_downgrade(database_url: str, marker_token: str) -> None:
    engine = create_engine(database_url, connect_args={"connect_timeout": 4})
    try:
        with engine.connect() as connection:
            database, address, port = connection.execute(
                text("SELECT current_database(), inet_server_addr()::text, inet_server_port()")
            ).one()
            _assert_local_identity_values(database, address, port, database_url)
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            table = connection.execute(
                text("SELECT to_regclass('public.genie_approval_audit')")
            ).scalar_one()
            index = connection.execute(
                text("SELECT to_regclass('public.ix_genie_approval_audit_pending_created')")
            ).scalar_one()
            marker = connection.execute(
                text(
                    "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                    "WHERE datname = current_database()"
                )
            ).scalar_one()
            if marker != _marker_for(database, marker_token):
                raise VerificationError("database verification marker changed during downgrade")
            if revision != "0006" or table is not None or index is not None:
                raise VerificationError("downgrade to 0006 did not remove audit table and index")
    finally:
        engine.dispose()


def _create_database(user: str) -> tuple[str, str, str]:
    from backend.app.core.db_urls import (
        disposable_test_database_marker,
        is_disposable_test_database_name,
    )

    database_name = new_database_name()
    if not is_disposable_test_database_name(database_name):
        raise VerificationError("generated disposable database name failed its own validator")
    token = secrets.token_urlsafe(32)
    marker = disposable_test_database_marker(database_name, token)

    admin = None
    try:
        admin = psycopg2.connect(**_connection_kwargs(user))
        admin.autocommit = True
        _assert_local_server(admin, expected_database=MAINTENANCE_DATABASE)
        with admin.cursor() as cursor:
            cursor.execute(
                "SELECT rolsuper OR rolcreatedb FROM pg_roles WHERE rolname = current_user"
            )
            row = cursor.fetchone()
            if not row or not row[0]:
                raise VerificationError("local PostgreSQL role lacks CREATEDB privilege")
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database_name,))
            if cursor.fetchone() is not None:
                raise VerificationError("generated database name collision; refusing reuse")
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
    except psycopg2.errors.DuplicateDatabase:
        raise VerificationError("generated database name collision; refusing reuse") from None
    except psycopg2.errors.InsufficientPrivilege:
        raise VerificationError("local PostgreSQL role lacks database-creation privilege") from None
    except VerificationError:
        raise
    except psycopg2.Error as exc:
        raise VerificationError(
            f"local PostgreSQL setup failed safely ({type(exc).__name__}); no target URL was used"
        ) from None
    except Exception as exc:
        raise VerificationError(
            f"local PostgreSQL setup failed safely ({type(exc).__name__}); no target URL was used"
        ) from None
    finally:
        if admin is not None:
            admin.close()

    print(f"DISPOSABLE_DATABASE={database_name}", flush=True)
    target = None
    try:
        target_kwargs = _connection_kwargs(user)
        target_kwargs["dbname"] = database_name
        target = psycopg2.connect(**target_kwargs)
        target.autocommit = True
        _assert_local_server(target, expected_database=database_name)
        with target.cursor() as cursor:
            cursor.execute(
                sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                    sql.Identifier(database_name), sql.Literal(marker)
                )
            )
            cursor.execute(
                "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s",
                (database_name,),
            )
            if cursor.fetchone()[0] != marker:
                raise VerificationError("new database marker could not be confirmed")
    except Exception:
        raise VerificationError(
            f"database {database_name} was created but its marker could not be verified; "
            "it is being preserved and no migrations were run"
        ) from None
    finally:
        if target is not None:
            target.close()

    password = os.environ.get("PGPASSWORD")
    return database_name, token, _make_database_url(user, password, database_name)


def run() -> str:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pg-user",
        default=os.environ.get("PGUSER") or getpass.getuser(),
        help="local PostgreSQL role (defaults to PGUSER or the current OS account)",
    )
    args = parser.parse_args()

    database_name, marker_token, database_url = _create_database(args.pg_user)
    with reserve_nonconnectable_port() as sentinel_port:
        child_env = _prepare_child_environment(
            database_url,
            marker_token,
            args.pg_user,
            nonconnectable_sentinel_url(sentinel_port),
        )
        with tempfile.TemporaryDirectory(prefix="twiggy-audit-tests-") as isolated_cwd:
            _run_child(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-c",
                    str(PYTEST_CONFIG),
                    str(POSTGRES_TESTS / "test_postgres_safety.py"),
                ],
                env=child_env,
                cwd=isolated_cwd,
            )
            _run_migration(child_env, isolated_cwd, "upgrade", "0006")
            _verify_revision(database_url, marker_token, "0006")
            _run_migration(child_env, isolated_cwd, "upgrade", "0007")
            _verify_revision(database_url, marker_token, "0007")
            _run_migration(child_env, isolated_cwd, "downgrade", "0006")
            _verify_downgrade(database_url, marker_token)
            _run_migration(child_env, isolated_cwd, "upgrade", "0007")
            _verify_revision(database_url, marker_token, "0007")
            _run_child(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-c",
                    str(PYTEST_CONFIG),
                    str(POSTGRES_TESTS),
                    "-m",
                    "postgres",
                    "-vv",
                    "--ignore",
                    str(MCP_MUTATION_TEST),
                ],
                env=child_env,
                cwd=isolated_cwd,
            )
    print(f"VERIFICATION_DATABASE_PRESERVED={database_name}", flush=True)
    return database_name


def main() -> int:
    try:
        run()
    except VerificationError as exc:
        print(f"POSTGRES_AUDIT_VERIFICATION_STOPPED: {exc}", file=sys.stderr, flush=True)
        return 2
    except Exception as exc:
        print(
            "POSTGRES_AUDIT_VERIFICATION_STOPPED: unexpected failure "
            f"({type(exc).__name__}); database is preserved and details were suppressed",
            file=sys.stderr,
            flush=True,
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
