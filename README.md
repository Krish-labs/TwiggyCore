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

## Stage 3 status — commerce API and carts

Migration `0003` (the local test database is now required at `0004` after Stage 4)
adds `carts` and `cart_items`. Guardrails live in `backend/app/services/` so the future MCP
server can share them; the REST routes are thin wrappers. All money is integer paise;
cart prices and totals are recomputed from the database.

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/v1/restaurants` | Filters: `cuisine`, `vegetarian`, `max_price_band` (1-4), `min_rating` (0-5), `max_eta_minutes` (>=1). Scoped to the profile city. |
| `GET` | `/api/v1/restaurants/{restaurant_id}/menu` | Diet/allergen-filtered menu. Closed restaurants (including malformed hours: `invalid_open_hours`) return 200 with `accepting_orders=false`; missing/unavailable ones return 404. |
| `GET` | `/api/v1/cart` | View the authenticated user's cart (allowed with unresolved allergens). |
| `POST` | `/api/v1/cart/items` | Body `{"dish_id":"D0001","quantity":1}`; adding an existing dish increments it. |
| `PATCH` | `/api/v1/cart/items/{dish_id}` | Body `{"quantity":2}` sets the absolute quantity (1-99). |
| `DELETE` | `/api/v1/cart/items/{dish_id}` | Remove an item; removing the last item deletes the cart. |

All six endpoints require `Authorization: Bearer <token>`. New-endpoint errors use
`{"detail": {"code", "message", "details"}}` (for example `PROFILE_ALLERGEN_UNRESOLVED`,
`RESTAURANT_CLOSED`, `ALLERGEN_CONFLICT`, `DIET_CONFLICT`, `CART_RESTAURANT_MISMATCH`,
`BUDGET_EXCEEDED`). One cart holds one restaurant; cross-city adds are allowed and
responses return the restaurant's city. Search, menu, add and PATCH fail closed for
unresolved profile allergens and untrusted allergen data; `GET /api/v1/cart` and
`DELETE /api/v1/cart/items/{dish_id}` stay available so the user can inspect and clean up
an existing cart. Malformed `open_hours` fails closed as
`closure_reason: "invalid_open_hours"`, and a cart view whose restaurant is no longer in
the source reports `"unavailable"`. Restaurant descriptions are never returned.

Cart mutations serialize on the user's cart row lock. Add re-validates the dish under
that lock and retries boundedly if a concurrent delete removes the cart, so concurrent
add/delete requests converge instead of failing spuriously.

**ETA:** Haversine distance (Earth radius 6371.0 km) from the profile's deterministic
per-city-centre coordinates to the restaurant, fixed 20 km/h travel speed,
`travel_minutes = ceil(distance_km * 3)`, `eta_minutes = prep_minutes + travel_minutes`.
Open hours use the IST clock. Details and all decisions are in
[`docs/DECISIONS.md`](docs/DECISIONS.md); the service layer is in
`backend/app/services/{restaurants,carts,eta,text_safety,menu,profiles}.py`.

```bash
TOKEN='<bearer token>'
curl -H "Authorization: Bearer $TOKEN" \
  'http://127.0.0.1:8000/api/v1/restaurants?cuisine=South%20Indian&vegetarian=true&max_price_band=2&max_eta_minutes=60'
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/restaurants/R001/menu
curl -X POST http://127.0.0.1:8000/api/v1/cart/items \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"dish_id": "D0001", "quantity": 1}'
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/cart
curl -X PATCH http://127.0.0.1:8000/api/v1/cart/items/D0001 \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"quantity": 2}'
curl -X DELETE -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8000/api/v1/cart/items/D0001
```

## Stage 4 status — orders, confirmation and lifecycle

Migration `0004` adds `order_confirmations`, `orders` and `order_items`. It is purely
additive; the local guarded PostgreSQL test database must be at revision `0004`.

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/v1/orders/preview` | Optional body `{"per_request_budget_paise": 50000}`. Locks/revalidates the current cart, stores a confirmation (15-minute expiry, hashed token, cart id, destination snapshot, effective budget, cart hash), returns order summary, destination, `confirmation_id`, `expires_at` and `requires_high_value_confirmation`. |
| `POST` | `/api/v1/orders` | Body `{"confirmation_id": "...", "acknowledge_high_value": false}`. Revalidates under locks, creates order + item snapshots, consumes the confirmation atomically, clears the cart. Returns `201` for a new order, `200` with the existing order for an idempotent replay. High-value orders above ₹2,000 require `acknowledge_high_value: true`. |
| `GET` | `/api/v1/orders` | Authenticated user's orders, newest first (`limit` 1-100 default 20, `offset` >= 0). |
| `GET` | `/api/v1/orders/{order_id}` | Owner-only order detail with immutable item/price/restaurant/delivery snapshots. |
| `POST` | `/api/v1/orders/{order_id}/track` | Deterministic simulator: advances `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` one state per call. |
| `POST` | `/api/v1/orders/{order_id}/cancel` | Cancellable only in `PLACED` or `ACCEPTED`; otherwise 409 `ORDER_NOT_CANCELLABLE`. Already-cancelled returns 200 idempotently. |

All six endpoints require bearer auth. Confirmation IDs are high-entropy secrets stored
only as SHA-256 hashes; unknown or other-user confirmations and missing/foreign orders
return 404. Preview and placement each use one consistent profile snapshot for budget,
allergens and delivery destination; a changed cart id, cart contents, dish price,
restaurant/dish eligibility, destination (`DELIVERY_DETAILS_CHANGED`) or budget
(`BUDGET_EXCEEDED`) rejects placement with structured errors. Consumed confirmations
are preserved for idempotency/audit (`orders.confirmation_id` is `RESTRICT`); only
expired unconsumed confirmations are eligible for cleanup via
`orders.purge_expired_confirmations` (no HTTP route). See
[`docs/DECISIONS.md`](docs/DECISIONS.md) for full Stage 4 decisions.

```bash
# After adding items to the cart (Stage 3 flow):
curl -X POST http://127.0.0.1:8000/api/v1/orders/preview \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}'
curl -X POST http://127.0.0.1:8000/api/v1/orders \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"confirmation_id": "<confirmation_id>", "acknowledge_high_value": false}'
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/api/v1/orders
curl -X POST -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8000/api/v1/orders/<order_id>/track
curl -X POST -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8000/api/v1/orders/<order_id>/cancel
```

## Stage 5 — Remote MCP server (Streamable HTTP)

The existing Twiggy commerce services are exposed through an authenticated remote MCP
server at exactly:

```text
POST/GET/DELETE /mcp
```

Transport is MCP Streamable HTTP using the official Python SDK `mcp==2.4.0`
(`MCPServer`, `streamable_http_app(stateless_http=True)`). The FastAPI app registers all
existing REST/health routes first, then mounts the MCP app at the root so the exact
public endpoint is `/mcp` (not `/mcp/mcp`). The host FastAPI lifespan enters and exits
`mcp.session_manager.run()`. No database migration is needed for Stage 5.

### Authentication

Every `/mcp` request must include the existing TwiggyCore bearer token obtained from
`POST /api/eval/token` or auth login:

```http
Authorization: Bearer <token>
```

The pure ASGI `BearerAuthMiddleware` validates the token on every request (initialize,
`tools/list`, `tools/call`, GET streams, DELETE) using the shared
`backend/app/services/auth.py::authenticate_bearer_token` helper (same checks as REST:
hash lookup, revocation, expiry, active user). Missing/invalid/revoked/expired tokens
and inactive users receive `401 Unauthorized` with `WWW-Authenticate: Bearer` before MCP
processing. Identity comes only from the validated token; `user_id` tool arguments or
client headers are never trusted. The authenticated identity is carried in a ContextVar
(reset after each request) and tool handlers receive it in worker threads.

### Available MCP tools (exactly eight)

| Tool | Arguments | Notes |
|---|---|---|
| `search_restaurants` | `cuisine?: str`, `vegetarian?: bool=false`, `max_price_band?: int 1-4`, `min_rating?: float 0-5`, `max_eta_minutes?: int >=1` | Profile city/diet/allergen-scoped search; sanitized names only, no descriptions. |
| `get_menu` | `restaurant_id: str` | Returns eligible dishes/profile context. Closed restaurants may return `accepting_orders=false` + `closure_reason`; ordering remains blocked. |
| `add_to_cart` | `dish_id: str`, `quantity?: int=1` | Strict integer 1-99; one-restaurant cart; diet/allergen/availability/budget rules enforced by service layer. |
| `view_cart` | none | Current user's cart with DB-recomputed prices; empty cart shape when none. |
| `preview_order` | `per_request_budget_paise?: int >=1` | Creates a 15-minute confirmation and returns order summary, destination, totals, effective budget, and high-value flag. Does not place an order. |
| `place_order` | `confirmation_id: str`, `acknowledge_high_value?: bool=false` | Atomic placement; returns order snapshot + `idempotent_replay`. See approval workflow below. |
| `track_order` | `order_id: str` | Owner-only; advances one simulated state per call: `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`. |
| `cancel_order` | `order_id: str` | Owner-only; cancellable only in `PLACED`/`ACCEPTED`; repeated cancel is idempotent. |

All tools reuse existing services (`backend/app/services/{restaurants,carts,orders}.py`)
through thin wrappers in `backend/app/mcp_server/tools/`; no commerce rules are
reimplemented in MCP. Responses are typed Pydantic models with integer paise and ISO-8601
timestamps.

### MCP output schema contract

Each tool declares an object-rooted MCP `outputSchema` that is a Pydantic union of its
success model and a shared structured error envelope
(`{"error":{"code":"...","message":"...","details":{...}}}`). Successful calls return the
existing success payload without a wrapper or field changes. Expected business errors
return `isError=true` with the same error envelope in `structuredContent`. Because both
branches are declared, clients that validate `structuredContent` against `outputSchema`
(including MCP Inspector CLI 2.20.0) accept structured business errors instead of
reporting an output-schema validation failure. The shared error models live in
`backend/app/mcp_server/schemas.py`; error mapping stays centralized in
`backend/app/mcp_server/errors.py`.

**Explicit order approval workflow:** `preview_order` never places an order. The calling
assistant must show the previewed summary to the customer and obtain explicit approval
before invoking `place_order`. `acknowledge_high_value` must be `true` only when the
customer explicitly agrees to an order strictly above Rs 2,000 (200000 paise); the tools
never set this flag automatically. Repeating `place_order` with the same confirmation
returns the existing order with `idempotent_replay=true` and creates no duplicate.

### MCP errors

- Authentication failures: HTTP `401` from middleware (`{"detail":"Unauthorized"}`).
- Expected business errors (`CommerceError` 4xx): MCP tool result with `isError=true`,
  `content` text, and `structured_content`:
  `{"error":{"code":"...","message":"...","details":{...}}}` using existing codes such as
  `BUDGET_EXCEEDED`, `ALLERGEN_CONFLICT`, `CONFIRMATION_EXPIRED`,
  `HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED`, `ORDER_NOT_CANCELLABLE`. This envelope conforms
  to every tool's declared output schema (its error union branch) and is never returned
  as a successful result.
- Internal/unexpected errors: generic `INTERNAL_ERROR` result with the same schema-valid
  envelope; details, SQL, tokens and stack traces are not exposed to the client.

### Connecting a client locally

```bash
# Start the API + MCP server (existing command)
uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# Obtain a local evaluation bearer token (never commit/share it)
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"nonveg","allergens":[],"city":"Bengaluru","budget":500}' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["token"])')
```

Connect an MCP client (Streamable HTTP) to `http://127.0.0.1:8000/mcp` with header
`Authorization: Bearer <TOKEN>`. For the MCP Inspector CLI locally (Node/npx required):

```bash
npx @modelcontextprotocol/inspector --cli --transport http \
  --server-url http://127.0.0.1:8000/mcp \
  --header "Authorization: Bearer $TOKEN" \
  --method tools/call --tool-name get_menu --tool-arg restaurant_id=R1
```

**Verification status:** MCP Inspector CLI **2.20.0** was run over Streamable HTTP
against a temporary local SQLite-backed server with a local eval token. All eight tools'
successful responses conformed to their declared output schemas, and structured business
errors (`RESTAURANT_NOT_FOUND`, `DISH_NOT_FOUND`, `ALLERGEN_CONFLICT`, `BUDGET_EXCEEDED`,
`CART_EMPTY`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`, `DELIVERY_DETAILS_CHANGED`,
`HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED`, `ORDER_NOT_CANCELLABLE`, `INTERNAL_ERROR`) returned
`isError=true` with visible code, message and safe details and no output-schema
validation failure. The Inspector browser UI and a live Vercel deployment have not been
tested. Automated tests use the official MCP Python client over a real loopback uvicorn
server.

### Transport security configuration

`MCP_ALLOWED_HOSTS` and `MCP_ALLOWED_ORIGINS` are comma-separated allowlists passed to
`TransportSecuritySettings` with DNS-rebinding protection enabled. Local defaults allow
only loopback hosts on any port and local HTTP/HTTPS origins. For deployment set exact
approved API hostnames and browser origins; wildcard `*` host/origin entries are rejected
at settings validation, and `:*` port wildcards are accepted only for loopback
development entries (non-loopback production hosts/origins must be exact values). Do not
disable DNS-rebinding protection. See `.env.example`
(placeholders only; never commit real `.env`).

### Stage 5 tests

```bash
# All non-PostgreSQL tests (includes real loopback MCP protocol/auth/workflow tests)
.venv/bin/python -m pytest backend/tests -m "not postgres" -q

# Guarded PostgreSQL suite (uses local twiggy_genie_test at revision 0004)
DATABASE_URL='postgresql+psycopg2://user@127.0.0.1:5432/twiggy_genie' \
TEST_DATABASE_URL='postgresql+psycopg2://user@127.0.0.1:5432/twiggy_genie_test' \
.venv/bin/python -m pytest backend/tests -m postgres -q

.venv/bin/ruff check --no-cache backend
.venv/bin/ruff format --check --no-cache backend
```

Not yet verified: live Vercel `/mcp` behavior and MCP Inspector browser-UI sessions
(Inspector CLI 2.20.0 was verified locally as described above). See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/DECISIONS.md`](docs/DECISIONS.md), and [`docs/POSTGRES_TESTING.md`](docs/POSTGRES_TESTING.md).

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
