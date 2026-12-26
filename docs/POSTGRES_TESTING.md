# PostgreSQL development and disposable test databases

The application uses `DATABASE_URL`; PostgreSQL tests use only the explicit
`TEST_DATABASE_URL`. The test harness sets `DATABASE_URL` to a non-connectable
local sentinel, so accidental application-engine use fails closed. Pytest fixtures
never create, drop, reset, or migrate databases.

## Disposable audit verification

Use the one-shot runner for PostgreSQL verification. It does not read `.env` and
accepts no arbitrary database URL or database name. It connects only to the local
`postgres` maintenance database on `127.0.0.1:5432`, requires `CREATEDB`, generates
a UUID-suffixed `twiggy_genie_audit_verify_...` name and a random verification
token, verifies the name is absent, and creates it without `IF NOT EXISTS`. A
comment on the new database stores the name-bound token hash; the token itself is
kept only in the runner process and its children. The runner explicitly blocks
`twiggy_genie`, `twiggy_genie_test`, and `schedulai`. A name collision, missing
privilege, marker mismatch, or host/database identity mismatch aborts; it never
reuses a database. The database is deliberately retained for inspection.

Set local PostgreSQL credentials through the normal libpq environment or local
password file, not `.env`; credentials and URLs are never printed. For example:

```sh
PGUSER='YOUR_LOCAL_POSTGRES_ROLE' \
uv run --python 3.12 python backend/scripts/verify_postgres_audit.py
```

If the local role lacks database-creation privileges or cannot authenticate to
loopback PostgreSQL, the runner stops without attempting a hosted or existing
application database.

## Migration and test sequence

The runner performs the following only on its newly created, marker-verified
database:

1. Upgrade from the empty database through `0006`; verify the baseline revision.
2. Upgrade to `0007`; inspect the audit table, constraints, four foreign keys,
   unique request ID, index, and timezone-aware timestamp.
3. Downgrade to `0006`; verify the audit table and index are gone.
4. Re-upgrade to `0007`; run the PostgreSQL test suite.

Alembic's `MIGRATION_TARGET=test` path validates the strict database-name pattern,
local host/port, and the verification marker from the local maintenance database
before connecting to the target. A prefix by itself is not authorization. The
pytest fixture repeats marker, actual database, server address, port, and revision
checks before yielding an engine. PostgreSQL selection without the runner's URL
and token fails closed. The harness never falls back to `DATABASE_URL`.

The runner excludes `backend/tests/test_postgres_mcp.py` because that file invokes
mutating MCP tools; approval audit tests use a mocked gateway. Existing cart,
rate-limit, and approval concurrency tests continue using uniquely scoped rows and
their existing narrow cleanup. A process interruption can leave the disposable
database or uniquely scoped test rows behind; no broad cleanup is performed.

Run the PostgreSQL verification:

```sh
uv run --python 3.12 python backend/scripts/verify_postgres_audit.py
```

Run non-PostgreSQL tests separately when appropriate:

```sh
uv run --python 3.12 pytest backend/tests -m "not postgres"
```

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

The current migration revision is `0007`. Verify the migration command and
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
