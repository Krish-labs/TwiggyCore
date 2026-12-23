# PostgreSQL development and test databases

The application uses `DATABASE_URL`. PostgreSQL integration tests use only the
separate database in `TEST_DATABASE_URL`; the application must never select that
setting as a fallback. Keep the test database separate because the PostgreSQL
tests include committed writes (notably the concurrent rate-limit test).

## Local configuration

Use placeholders in shell configuration and replace them locally. Do not commit
real credentials. Passwordless URLs work only when the local PostgreSQL access
rules permit the selected account to connect without a password.

```sh
export DATABASE_URL='postgresql+psycopg2://YOUR_POSTGRES_USER@127.0.0.1:5432/twiggy_genie'
export TEST_DATABASE_URL='postgresql+psycopg2://YOUR_POSTGRES_USER@127.0.0.1:5432/twiggy_genie_test'
```

If a password is required, include a URL-encoded password in each URL locally.
Do not put an actual password in documentation, shell history, or committed files.

Check PostgreSQL and create the test database only when it is absent:

```sh
pg_isready -h 127.0.0.1 -p 5432
export PGUSER='YOUR_POSTGRES_USER'
if psql -h 127.0.0.1 -p 5432 -d postgres -Atqc \
  "SELECT 1 FROM pg_database WHERE datname = 'twiggy_genie_test'" | grep -qx 1; then
  echo 'twiggy_genie_test already exists'
else
  createdb -h 127.0.0.1 -p 5432 twiggy_genie_test
fi
psql -h 127.0.0.1 -p 5432 -d twiggy_genie_test -Atqc \
  'SELECT current_database(), inet_server_addr(), inet_server_port()'
```

## Migrations

Alembic requires an explicit `MIGRATION_TARGET`. For the test database, the
target is `test`; Alembic selects `TEST_DATABASE_URL` only after validating that
it is PostgreSQL with the supported driver, has a valid host and port, is named
exactly `twiggy_genie_test`, and differs from the parsed `DATABASE_URL` target.
There is no fallback to the development URL.

After confirming the environment variables point to the intended databases,
apply the migrations to the test database with:

```sh
MIGRATION_TARGET=test \
DATABASE_URL="$DATABASE_URL" \
TEST_DATABASE_URL="$TEST_DATABASE_URL" \
uv run --python 3.12 alembic -c backend/alembic.ini upgrade head
```

This explicit command is separate from test execution. Pytest fixtures do not
create databases or run migrations; they require the test database to already
be at Alembic revision `0006` (`0006_genie_approval_streaming.py`, Stage 6 Phase 4). Do not use
an arbitrary URL override to target a database, and never run this command
against Neon or production. For rollback verification on the guarded test
database only: `MIGRATION_TARGET=test DATABASE_URL="$DATABASE_URL"
TEST_DATABASE_URL="$TEST_DATABASE_URL" uv run --python 3.12 alembic -c
backend/alembic.ini downgrade 0004`, followed by the `upgrade head` command
above.

## Test selections

Run non-PostgreSQL tests without connecting to PostgreSQL:

```sh
uv run --python 3.12 pytest backend/tests -m "not postgres"
```

Run the PostgreSQL integration suite with both database variables configured:

```sh
uv run --python 3.12 pytest backend/tests -m postgres -vv
```

Explicit PostgreSQL selection without `TEST_DATABASE_URL` fails during
collection. The test fixture validates the configured URL before connecting,
then checks the actual connected database name, host, port, and Alembic revision
before yielding an engine. It never falls back to `DATABASE_URL`.

## Transaction and concurrency fixture behavior

Most PostgreSQL integration tests use an outer transaction and a SQLAlchemy
session configured with `join_transaction_mode="create_savepoint"`. If
application code calls `Session.commit()`, it releases the session savepoint;
the fixture's outer transaction remains open and is rolled back at teardown.
The rollback probe checks from a separate connection that a test-created user
was not made visible by the application commit. The fixture does not drop,
truncate, reset, create, or migrate the database.

The rate-limit concurrency test intentionally uses a different pattern. Each
worker gets its own engine-managed session and makes a real commit so concurrent
PostgreSQL upserts contend on the same counter. Its unique endpoint and hashed
synthetic client identity scope the counter. A `finally` cleanup deletes only
that run's matching endpoint and client hash. The fixed test clock keeps all
workers in one rate-limit window, while a start barrier and database statement
timeout bound worker waits. If the test process is forcibly terminated before
its `finally` block executes, its uniquely identified counter row could remain;
the test does not perform broad cleanup.

The Stage 3 cart concurrency tests (`backend/tests/test_postgres_commerce.py`)
also use real commits from separate engine sessions. Each test creates a
uniquely identified user, restaurant(s) and dish(es), runs workers that contend
on cart creation/locking or on add-versus-delete-last-item, and in `finally`
deletes only that run's user (cascading carts and items), dishes and
restaurants. The validation-under-lock and add-versus-delete tests coordinate by
polling `pg_stat_activity` from fresh connections for the worker's unique
`application_name` while it waits on a row lock; the add-versus-delete test
pauses the first upsert briefly so a concurrent last-item delete commits between
the upsert and the lock, then asserts the bounded retry converges. If the process
is killed before `finally`, those uniquely identified rows could remain; no broad
cleanup is performed.

## Database-enforced profile gaps

Two profile invariants are not enforced by the database schema:

- Allergen match consistency is not a database constraint. The database does
  not require a `resolved` allergen input to have at least one canonical match,
  or an `unresolved` input to have zero matches. Profile-readiness service logic
  checks these relationships and fails closed when it encounters inconsistent
  rows, but direct database writes can still create them.
- The profile `city` column has no database check restricting values to the six
  supported cities. API validation normalizes and rejects unsupported cities;
  direct database writes are not constrained to that list.

## Production migration procedure (documentation only)

Production uses a separate hosted PostgreSQL database and must never use the local
`twiggy_genie_test` target. Before execution, confirm the provider/project/database name,
region, and hostname from a redacted connection-target view, and get the exact new
production target reviewed. Configure TLS and backup/retention, and store `DATABASE_URL`
only in the deployment provider's secret manager. Do not run these commands as part of
this test guide or against an unverified target.

The explicit migration guard requires `APP_ENV=production`, a remote
`postgresql+psycopg2` host, and a database name other than `twiggy_genie_test`:

```sh
APP_ENV=production MIGRATION_TARGET=production uv run --frozen --python 3.12 \
  alembic -c backend/alembic.ini upgrade head
```

The current migration revision is `0006`. Verify the migration command and
`alembic_version` before dataset initialization. Do not downgrade a production database
for routine rollback; use a forward migration or the provider's reviewed backup
procedure.

Use only the existing transactional seeder. Its manifest/checksum and JSON/CSV parity
checks run before changes; rows absent from the source are soft-deactivated, so confirm the
dataset version and target first. Mount `data/raw/twiggy_genie_v1` read-only and let the
secret manager inject the reviewed `DATABASE_URL`:

```sh
APP_ENV=production uv run --frozen --python 3.12 \
  python backend/scripts/ingest.py --data-dir data/raw/twiggy_genie_v1
```

Use read-only queries to verify restaurants, dishes, and allergen associations. The
tracked manifest expects 120 restaurants and 3,000 dishes; hosted counts are currently
unknown. No production migration or seed has been executed.
