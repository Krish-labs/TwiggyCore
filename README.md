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

1. Create a `.env` from `.env.example` and set `DATABASE_URL`
   (e.g. `postgresql+psycopg2://krishgupta@localhost:5433/twiggy_genie`).
2. Install dependencies: `uv pip install -r backend/requirements.txt`
   (or `pip install -r backend/requirements.txt`).
3. Apply the schema: `cd backend && DATABASE_URL="$DATABASE_URL" alembic upgrade head`.
4. Seed the dataset: `python backend/scripts/ingest.py --data-dir data/raw/twiggy_genie_v1 --db-url "$DATABASE_URL"`.
5. Run tests: `python -m pytest backend/tests` (tests use in-memory SQLite).

## Rules

See `AGENTS.md`. Key rules: fail closed, one implementation (MCP tools call the same
services as the REST API), money in integer paise, supplied dataset IDs preserved.

## Stage 1 status

- Schema + Alembic migration (`backend/migrations/versions/0001_initial_schema.py`)
- Idempotent seed script (`backend/scripts/ingest.py`)
- Menu candidate queries with diet/allergen/availability filters (`backend/app/services/menu.py`)
- Tests: `python -m pytest backend/tests` (19 passed as of 2026-12-21)
- Dataset report: `docs/data_report.md`
