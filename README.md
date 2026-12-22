# Twiggy Genie

Food-delivery commerce backend (Python 3.12, FastAPI, SQLAlchemy, Alembic, PostgreSQL),
a remote MCP server (Streamable HTTP) exposing it as tools, and "Genie", a web chat agent
that uses those same MCP tools.

## Stack (defaults)

- Backend: Python 3.12, FastAPI, SQLAlchemy, Alembic, Pydantic
- Database: PostgreSQL
- MCP server: official MCP Python SDK
- Agent: LangGraph, any tool-calling LLM
- Frontend: React + Vite, streaming over SSE
- Tests: pytest. Lint/format: ruff. Package manager: uv

## Layout

```
backend/
  app/        # backend code (models, services)
  scripts/    # seed, eval runner
  tests/      # pytest tests
  migrations/ # Alembic migrations
data/raw/    # dataset, supplied by the human
docs/        # BRIEF.md, PLAN.md, DECISIONS.md, AI_USAGE.md
```

## Setup

1. Install Python 3.12 and uv, then run `uv sync --python 3.12`.
2. Set `DATABASE_URL` in `.env` to the development database. The application always
   uses this setting. `TEST_DATABASE_URL` is reserved for explicitly guarded tests.
3. For local passwordless PostgreSQL, use a URL without a password, replacing the
   placeholder username, for example
   `postgresql+psycopg2://YOUR_POSTGRES_USER@127.0.0.1:5432/twiggy_genie`, only when
   the server's `pg_hba.conf` allows that local account to connect without a password.
4. Alembic requires an explicit target. Development: `MIGRATION_TARGET=development DATABASE_URL="$DATABASE_URL" uv run --python 3.12 alembic -c backend/alembic.ini upgrade head`. Test: `MIGRATION_TARGET=test DATABASE_URL="$DATABASE_URL" TEST_DATABASE_URL="$TEST_DATABASE_URL" uv run --python 3.12 alembic -c backend/alembic.ini upgrade head`. Test target validation requires the exact
   `twiggy_genie_test` database and a different normalized host/port/database target.
5. Seed the dataset with `uv run --python 3.12 python backend/scripts/ingest.py
   --data-dir data/raw/twiggy_genie_v1 --db-url "$DATABASE_URL"`.
6. Read [PostgreSQL test setup and verification](docs/POSTGRES_TESTING.md) before
   creating or migrating the dedicated test database. Run SQLite/unit tests with
   `uv run --python 3.12 pytest backend/tests -m "not postgres"`.

Create and verify the dedicated test database explicitly before using a test-target
migration. Never point `TEST_DATABASE_URL` at the development database. The app does
not select `TEST_DATABASE_URL`; test fixtures must inject it deliberately.

## Rules

See `AGENTS.md`. Key rules: fail closed, one implementation (MCP tools call the same
services as the REST API), money in integer paise, supplied dataset IDs preserved.

## Stage 1 status

- Schema + Alembic migration (`backend/migrations/versions/0001_initial_schema.py`)
- Idempotent seed script (`backend/scripts/ingest.py`)
- Menu candidate queries with diet/allergen/availability filters (`backend/app/services/menu.py`)
- Tests: `python -m pytest backend/tests` (19 passed as of 2026-12-21)
- Dataset report: `docs/data_report.md`

## Getting a test token

With the server running locally:

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500}'
```

The response is `{"token": "..."}`. Each call creates a new user.
`budget` is in rupees, `address` is optional, and unknown fields are rejected.
Send the token as `Authorization: Bearer <token>`. Do not commit or share tokens.
