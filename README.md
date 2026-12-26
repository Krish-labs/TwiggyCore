# Twiggy Genie

Food-delivery commerce backend (Python 3.12, FastAPI, SQLAlchemy, Alembic, PostgreSQL),
a remote MCP server (Streamable HTTP) exposing it as tools, and "Genie", a web chat agent
that uses those same MCP tools. Stage 6 Phases 0–5 are implemented locally: secure BFF sessions,
the LangGraph agent, encrypted durable order approval, and persisted SSE streaming.
`place_order` is excluded from all model tool lists and can be called only by the trusted
approval service after authenticated user actions. The frontend calls only the Genie BFF;
it never receives a Twiggy bearer token. Public live-link behavior is not verified.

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
  app/        # backend code (models, services, MCP, evaluation package)
  scripts/    # seed, direct-MCP evaluation runner
  tests/      # pytest tests
  migrations/ # Alembic migrations
evals/
  fixtures/   # stage6_scenarios.json, supplied_intent_plans.json
  results/    # git-ignored run artifacts (README/.gitkeep tracked)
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
4. Alembic requires an explicit target. Development: `MIGRATION_TARGET=development DATABASE_URL="$DATABASE_URL" uv run --python 3.12 alembic -c backend/alembic.ini upgrade head`. For PostgreSQL verification, use the isolated runner in [docs/POSTGRES_TESTING.md](docs/POSTGRES_TESTING.md); it creates a uniquely named, marker-verified local database and performs the migration cycle without reading `.env`. Never point test commands at an existing application database, Neon, or production.
4a. For Genie BFF sessions, generate a local base64-encoded 32-byte AES-256-GCM key
   (`python -c "import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())"`)
   and set `GENIE_TOKEN_ENCRYPTION_KEY` in `.env` (never commit it). Production/preview
   requires a valid key and secure cookies. For local HTTP development only, set
   `GENIE_COOKIE_SECURE=false`; set exact `GENIE_ALLOWED_ORIGINS` for your frontend.
5. Seed the dataset with `uv run --python 3.12 python backend/scripts/ingest.py
   --data-dir data/raw/twiggy_genie_v1 --db-url "$DATABASE_URL"`.
6. Read [PostgreSQL test setup and verification](docs/POSTGRES_TESTING.md) before running PostgreSQL tests. The fixtures never create or migrate databases, never select `TEST_DATABASE_URL` as an application fallback, and require the runner-issued verification marker. Run SQLite/unit tests with `uv run --python 3.12 pytest backend/tests -m "not postgres"`.

## Rules

See `AGENTS.md`. Key rules: fail closed, one implementation (MCP tools call the same
services as the REST API), money in integer paise, supplied dataset IDs preserved.

## Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on pushes and pull requests:

- **Backend job:** `uv lock --check`, `uv sync --frozen --python 3.12`, Ruff check, Ruff
  format check, and the non-PostgreSQL pytest selection with a non-connectable
  `DATABASE_URL` sentinel. Tests use in-memory/temporary SQLite fixtures only.
- **Frontend job:** `npm ci`, `npm run typecheck`, `npm test`, and `npm run build` on
  Node 22.
- **Not in CI:** PostgreSQL tests. They require a runner-created, marker-verified
  disposable database and `TWIGGY_PG_TEST_VERIFICATION_TOKEN`; they remain a separate
  local workflow documented in [docs/POSTGRES_TESTING.md](docs/POSTGRES_TESTING.md).
  CI uses no production databases, provider keys, or deployment secrets.

## Feature status

| Area | Implemented | Automated tests | Recorded local verification | Unverified or unavailable |
|---|---|---|---|---|
| Auth, profiles, eval token | Argon2 passwords, hashed bearer tokens, profile fields, `POST /api/eval/token` | Backend unit/API tests for invalid, expired, revoked and cross-user access | Local SQLite-based suites pass | No public deployment; no profile-edit endpoint after onboarding |
| Commerce API | Search filters, deterministic ETA, diet/allergen-filtered menus, one-restaurant carts | Search, menu, cart, guardrail and isolation tests | Local suites pass; PostgreSQL suites passed on an earlier disposable DB | "Price" is the restaurant `price_band` filter only; no rupee-price search parameter |
| Orders and lifecycle | Preview, atomic confirmation, idempotent placement, high-value rule, lifecycle, cancel | Service/API tests; prior guarded PostgreSQL concurrency runs | Local suites pass | PostgreSQL concurrency not rerun in the latest pass |
| MCP server | Streamable HTTP `/mcp`, bearer auth on every request, exactly eight typed tools | Real loopback official-client tests; output-schema tests | MCP Inspector CLI 2.20.0 over local SQLite (recorded) | Public `/mcp`, Inspector browser UI and third-party MCP clients are unverified |
| Genie BFF sessions | HttpOnly cookie, encrypted Twiggy token, CSRF/Origin checks, owner-scoped conversations | Session, custody, isolation, expiry and replay tests | Local suites pass | Hosted cookie/proxy behavior unverified |
| LangGraph agent | Bounded graph, official `mcp.Client`, policy, prompt, provider adapter, redaction | Graph, policy, tool-schema, injection and BFF tests; scripted conversational eval | Scripted 11-scenario eval passed (recorded) | **No live LLM provider has been configured or evaluated**; see `docs/RELEASE_CHECKLIST.md` |
| SSE streaming | Persisted events, stable IDs, replay, `Last-Event-ID`, idempotent turns | Parser, pagination, replay, approval and frontend tests | Local suites pass | **Incremental assistant text is unavailable** (graph buffers until a tool-free turn completes); production proxy behavior unverified |
| Approval, audit and recovery | Encrypted confirmation custody, separate high-value action, audit rows, stale/unknown handling | Approval, idempotency, encryption, audit, stale-placement tests | Local suites pass; disposable PostgreSQL audit run recorded historically | Live browser approval flow and newly revalidated PostgreSQL concurrency are unverified; consent attribution remains unresolved |
| React frontend | Onboarding, history, chat, tool activity, cards, cart, preview and approval UI | 64 Vitest tests plus strict TypeScript and production build | Local layout inspection and builds pass | **No public live link is deployed or verified** |
| Deployment | Multi-stage Dockerfile, single-worker command, readiness check, runbook | Route-precedence and config tests | Local image build and route smoke recorded | No hosted deployment, seed or migration has run |
| Evaluations | Direct-MCP harness (40 intent plans, 15 fixtures) and scripted conversational mode | Runner unit tests and integration tests | Recorded: 46 executed/46 passed direct baseline; 11/11 scripted conversations | **No real-LLM conversational evaluation has been run**; provider cost is `null`; 9 supplied intents are skipped with reasons |
| Bonus features | None | — | — | Voice, Hinglish, group orders and time/weather suggestions are not implemented |

The detailed phase history and constraints are in the sections below. Nothing in this
table is a claim of hosted or live-verified behavior.

## Stage 1 status

- Schema + Alembic migration (`backend/migrations/versions/0001_initial_schema.py`)
- Idempotent seed script (`backend/scripts/ingest.py`)
- Menu candidate queries with diet/allergen/availability filters (`backend/app/services/menu.py`)
- Tests: `python -m pytest backend/tests` (19 passed as of 2026-12-21)
- Dataset report: `docs/data_report.md`

## Stage 3 status — commerce API and carts

Migration `0003` adds `carts` and `cart_items`. The repository migration head is `0007`;
the normal local development database `twiggy_genie` was last recorded at revision `0006`,
and repository head does not mean that revision was applied to any particular database.

Guardrails live in `backend/app/services/` so the future MCP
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
additive; Stage 4 required revision `0004`. The guarded PostgreSQL test path uses a
runner-created disposable database at repository head `0007`; the normal local
development database `twiggy_genie` is separate and was last recorded at `0006`.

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
| `search_restaurants` | `cuisine?: str`, `vegetarian?: bool=false`, `max_price_band?: int 1-4`, `min_rating?: float 0-5`, `max_eta_minutes?: int >=1` | Profile city/diet/allergen-scoped search; sanitized names only, no descriptions. `max_price_band` is a restaurant category, not a rupee budget; there is no rupee-budget search argument or conversion. |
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
validation failure. The Inspector browser UI and any deployed `/mcp` endpoint have not
been tested. Automated tests use the official MCP Python client over a real loopback uvicorn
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

# Creates a uniquely named disposable local database, migrates through 0007,
# runs PostgreSQL tests that do not invoke mutating MCP tools, and preserves the DB.
.venv/bin/python backend/scripts/verify_postgres_audit.py

.venv/bin/ruff check --no-cache backend
.venv/bin/ruff format --check --no-cache backend
```

Not yet verified: deployed `/mcp` behavior and MCP Inspector browser-UI sessions
(Inspector CLI 2.20.0 was verified locally as described above). See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/DECISIONS.md`](docs/DECISIONS.md), and [`docs/POSTGRES_TESTING.md`](docs/POSTGRES_TESTING.md).

## Stage 6 status — Genie architecture, evaluation, BFF, agent, streaming, approval, and frontend (Phase 0–5)

Phase 0 records the architecture and exact-eight-tool decision; Phase 1 preserves the
direct MCP baseline; Phase 2 provides secure sessions and persistence; Phase 3 adds the
bounded LangGraph agent, official MCP client adapter, provider-independent model interface,
and deterministic conversational evaluation. Phase 4 adds durable user approval and
high-value acknowledgement, MCP-only placement, idempotent turns, and SSE replay. Phase 5
adds a responsive React/Vite client and deterministic frontend tests. Phase 7 deployment
preparation is documented below; hosting and live-link verification remain open.

### Phase 5 frontend

```bash
cd frontend
npm ci
npm test
npm run typecheck
npm run build
npm run dev
```

Vite proxies `/api` to `http://127.0.0.1:8000` by default. Set the non-secret
`GENIE_API_PROXY_TARGET` environment variable to change the local proxy. For a separate
API origin, set public `VITE_API_BASE_URL`; the BFF must explicitly allow that exact
Origin, and the cookie attributes must support the selected same-site topology.
FastAPI serves `frontend/dist` after registered API routes and before the existing
root-mounted MCP app. Its guarded GET fallback excludes `/mcp`, `/api/*`, `/health/*`,
`/docs`, `/openapi.json`, and `/redoc`; unmatched paths with file extensions return 404.
Keep SSE traffic on one backend process because Phase 4 workers are in-process. A
Dockerfile builds both frontend and backend into one long-running image. No provider or
public URL is configured.

The app supports demo/register/login/session restore/logout, conversation history,
restaurant/menu cards from sanitized persisted tool results, confirmed cart snapshots,
POST-based SSE streaming/replay with the same idempotency key, order preview, explicit
approval, and separate high-value acknowledgement. Tracking and cancellation go through
the existing agent; there is no frontend-side commerce API. See the [Round 2 requirement
matrix](docs/ROUND2_REQUIREMENTS.md) and [walkthrough](docs/ROUND2_WALKTHROUGH.md).

Dish names, prices, ratings, and restaurant availability are rendered from structured
MCP results. The assistant's post-search/menu text points to those cards instead of
repeating model-generated catalog facts. A Genie cart add is allowed only with the
exact dish ID from the latest successful `get_menu` response in the current turn; the
MCP commerce service still rechecks availability and ordering rules.

### Genie BFF sessions and persistence (Phase 2)

All Genie endpoints are under `/api/genie`; the browser never receives a Twiggy bearer
token. Existing `/api/eval/token`, `/api/v1/auth/*`, commerce, orders, and `/mcp`
contracts are unchanged.

| Method | Path | Notes |
|---|---|---|
| `POST` | `/api/genie/session/demo` | Existing eval-token profile rules; server creates Twiggy user/token, stores it encrypted, sets cookie, returns safe session + CSRF token. Requires allowed `Origin` and `X-Genie-Request: 1`. |
| `POST` | `/api/genie/session/register` | Reuses existing registration/password hashing + bearer token issuance; sets cookie; returns safe session. Requires `Origin` + `X-Genie-Request: 1`. |
| `POST` | `/api/genie/session/login` | Reuses existing password verification/token issuance; rotates any previous cookie session. Requires `Origin` + `X-Genie-Request: 1`. |
| `POST` | `/api/genie/session/logout` | Revokes Genie session + associated Twiggy token, clears cookie; idempotent. Authenticated calls require `X-Genie-CSRF`. |
| `GET` | `/api/genie/session` | Safe user/profile fields, session expiry, and CSRF token only; never raw session id, bearer token, hash, ciphertext, nonce, or key. |
| `POST` | `/api/genie/conversations` | Owner-scoped create; optional `{"title": "..."}`; requires session + `X-Genie-CSRF` + allowed `Origin`. |
| `GET` | `/api/genie/conversations` | Lists only the authenticated user's conversations. |
| `GET` | `/api/genie/conversations/{id}` | Owner-scoped metadata; other users receive 404 `Conversation not found`. |
| `POST` | `/api/genie/conversations/{id}/messages` | Runs and persists one authenticated Genie turn; requires an `Idempotency-Key`, session, CSRF, and allowed Origin. |
| `POST` | `/api/genie/conversations/{id}/messages/stream` | Fetch/ReadableStream SSE; requires an `Idempotency-Key`, session, CSRF, and allowed Origin. Reuse the key to attach/replay; pass `Last-Event-ID` to resume after a sequence. |
| `GET` | `/api/genie/conversations/{id}/messages` | Owner-scoped ordered messages (`after_sequence`, `limit`). |
| `GET` | `/api/genie/conversations/{id}/events` | Owner-scoped ordered events (`after_sequence`, `limit`); internal append only. |
| `GET` | `/api/genie/cart` | Authenticated, Origin/CSRF-protected cart refresh through official MCP `view_cart`; does not call the model. |
| `GET` | `/api/genie/pending-orders/{id}` | Safe pending summary/status; session, ownership, Origin, and CSRF required. |
| `POST` | `/api/genie/pending-orders/{id}/approve` | Direct authenticated approval. At or below ₹2,000, invokes placement through official MCP; above it returns `AWAITING_HIGH_VALUE_ACK`. |
| `POST` | `/api/genie/pending-orders/{id}/acknowledge-high-value` | Separate authenticated action required above ₹2,000; then placement goes through official MCP. |
| `POST` | `/api/genie/pending-orders/{id}/reject` | Rejects the local pending approval; Stage 4 confirmation then expires unused. |

- **Cookie:** `twiggy_genie_session`, `HttpOnly`, `SameSite=Lax`, `Path=/api/genie`, no
  `Domain`, `Max-Age` equal to `GENIE_SESSION_TTL_HOURS`, `Secure` by default
  (`GENIE_COOKIE_SECURE=true` required in production/preview; local HTTP development can
  explicitly set `false`). Only a SHA-256 hash of the 256-bit browser session id is
  stored.
- **Twiggy token custody:** encrypted at rest with AES-256-GCM (fresh 12-byte nonce;
  AAD bound to session + user id) using base64 `GENIE_TOKEN_ENCRYPTION_KEY` (32 bytes).
  Missing/invalid key prevents startup in production/preview and makes session creation
  fail safely with 503 in local development; tokens are never stored/returned in plaintext.
- **Expiry/revocation:** absolute expiry is fixed at creation (`GENIE_SESSION_TTL_HOURS`,
  default 24); idle timeout (`GENIE_SESSION_IDLE_TIMEOUT_MINUTES`, default 120) is checked
  separately; activity updates do not extend expiry. Expired, idle, revoked, inactive,
  revoked-underlying-token, and corrupted-ciphertext sessions get 401. Login/register/demo
  rotate an existing cookie session; logout is idempotent and also safe when the Twiggy
  token is already revoked.
- **CSRF/Origin:** exact `GENIE_ALLOWED_ORIGINS` allowlist (no wildcards; production/
  preview rejects loopback origins); state-changing requests require allowed `Origin`.
  Unauthenticated bootstrap routes require custom header `X-Genie-Request: 1`; authenticated
  state-changing routes require `X-Genie-CSRF` matching the session token in constant time.
- **Conversations:** migration `0005_genie_bff.py` adds `genie_sessions`,
  `genie_conversations`, `genie_messages`, `genie_conversation_events` with unique
  session hash and unique `(conversation_id, sequence)` ordering. Every operation verifies
  owner from the server-side session. The message POST accepts user text only and invokes
  the trusted agent service; clients cannot append assistant/tool messages or events.
  Service helpers reject sensitive event payload keys.
- **Durable approval and idempotency:** migration `0006_genie_approval_streaming.py` adds
  `genie_turns`, `genie_tool_executions`, and `genie_pending_orders`. Turn keys are unique
  per user and bound to a request hash. Tool intent is committed before MCP execution; only
  safe result summaries are stored. A stale in-flight mutation becomes `OUTCOME_UNKNOWN`
  and is never automatically retried. Stage 4 confirmation IDs are AES-256-GCM encrypted
  with fresh nonces and AAD bound to pending-order, user, and conversation IDs. Only the
  opaque pending-order UUID and sanitized preview reach model/browser context. Model tool
  registration permanently excludes `place_order`; the approval service alone calls it.
- **Approval audit:** migration `0007_genie_approval_audit.py` adds
  `genie_approval_audit`. Each accepted approval/acknowledgement/rejection action starts
  as `PROCESSING` and is finalized from authoritative pending-order state; a server UUID
  correlates audit row, response header, and logs. It is not consent evidence. An audit
  that cannot be finalized remains `PROCESSING` for later read-only reconciliation from
  persisted state, with ambiguous placement outcomes left unresolved.
- **SSE event protocol:** each event has a stable `conversation_id:sequence` ID, event name,
  and JSON data with conversation, turn, sequence, and safe payload. Events are written to
  `genie_conversation_events` before being sent. Supported event names include
  `turn_started`, `assistant_delta`, `tool_call_started`, `tool_call_completed`,
  `tool_call_failed`, `cart_updated`, `order_preview`, `approval_required`,
  `high_value_ack_required`, `order_placed`, `order_rejected`, `assistant_completed`, and
  `error`. The provider adapter parses provider SSE chunks incrementally, but the agent
  graph buffers assistant text until a tool-free provider turn completes; tool-call turns
  and catalog responses may suppress or replace generated text. Persisted SSE replay is
  implemented; live assistant-text delivery is not.
- **Reconnect and process lifecycle:** resend the same POST and idempotency key to attach
  or replay; `Last-Event-ID` skips already processed event sequences. Completed turns and
  mutations are not rerun. A browser disconnect leaves the server task running. After a
  process restart, an active turn remains stored until the same key is resumed; after ten
  minutes stale mutation intents are marked unknown. No distributed worker or automatic
  reconciliation is implemented, so ambiguous placements require manual reconciliation.
- **Recovery, audit, and approval limits:** a stale `PLACING` pending order is moved to
  `OUTCOME_UNKNOWN` by a conditional update when its owner reads it after ten minutes;
  terminal states are never overwritten and a placement is never replayed automatically.
  `PROCESSING` approval audits are reconciled only from persisted pending-order state on
  status reads; ambiguous `PLACING`/`OUTCOME_UNKNOWN` evidence stays unresolved and no
  placement is retried. `OUTCOME_UNKNOWN` offers only a read-only authenticated owner
  status refresh. Orders at or below ₹2,000 place after one explicit approval; totals
  strictly above ₹2,000 require a separate high-value acknowledgement. Session, Origin,
  and CSRF checks prove authenticated browser request context, not who operated the
  browser, so they are not proof of personal consent.
- **Migration status and safeguard:** repository head is `0007` (audit table); the normal
  local development database `twiggy_genie` was last recorded at `0006`. `0007` was
  prepared for that database but not applied. `MIGRATION_TARGET=development` now accepts
  only loopback PostgreSQL on port `5432` targeting `twiggy_genie`, with no query
  overrides; this static guard cannot prove OS-level host resolution, server identity, or
  role ownership, so verify the redacted target before running Alembic. The guarded
  disposable test database was verified through `0007`; repository head is not an
  applied-revision claim.
- **Remaining release prerequisites:** PostgreSQL concurrency tests require a newly
  revalidated disposable database marker, staging must verify reverse-proxy/SSE behavior,
  and consent attribution, live provider compatibility, and true live assistant text
  remain unresolved.

### Evaluation harness

The harness runs deterministic plans through the real Stage 5 `/mcp` Streamable HTTP
endpoint with the official Python `mcp.Client`, an isolated temporary SQLite database
outside the repository, and the existing `/api/eval/token` flow. It never uses Neon,
production data, migrations, or `.env` credentials.

```bash
# Run the full direct MCP baseline (40 supplied intents + 15 stage6 fixtures)
.venv/bin/python backend/scripts/eval_mcp_baseline.py

# Run selected scenarios only
.venv/bin/python backend/scripts/eval_mcp_baseline.py --scenario S07_explicit_approval

# Run the separate deterministic conversational evaluation (no paid model calls)
.venv/bin/python backend/scripts/eval_mcp_baseline.py --mode conversational_genie
```

Direct baseline runs write `config.json`, `raw.jsonl`, `summary.json`, and `summary.md`.
Conversational runs write `conversational.json` and `conversational.md`. Run directories
are ignored by Git; only `evals/results/README.md` and `.gitkeep` are tracked. Sensitive
tokens, confirmation IDs, addresses, and Authorization headers are redacted.

The baseline covers 40 supplied intents plus 15 deterministic fixtures in
`evals/fixtures/stage6_scenarios.json` (closed restaurant, unavailable/quarantined dish,
empty cart, invalid quantity, restaurant switching, vague approval, explicit approval,
high-value without acknowledgement, exactly Rs 2,000, above Rs 2,000, expired
confirmation, changed cart, changed delivery/price, cross-user isolation, and prompt
injection catalog exposure). Baseline run reported 46 executed (31 supplied intents + 15
fixtures), 46 passed, 0 failed, 0 safety violations, and 9 supplied intents explicitly
skipped with reasons. This is a **direct MCP baseline only**: natural-language
understanding, clarification quality, and conversational task success are
`NOT_APPLICABLE`, and provider cost is `null` because no LLM is used.

Conversational mode runs eleven scripted scenarios through the Genie turn service and real
local MCP transport. It reports separate scenario success, clarifications, MCP calls,
latency, dietary/allergen/budget violations, prompt-injection resistance, unauthorized
tool calls, cart mutations, unauthorized placement, provider/model, and cost. It measures
deterministic policy and integration, not natural-language model quality; no live provider
is called by default and the cost is `null`. The model receives only whether a delivery
address is saved, not the address itself. Results are written in a separate conversational
artifact from the historical baseline.

This is a **scripted deterministic** check: the model turns are fixtures, so success
measures Genie policy, persistence and real local MCP integration. It is not a real-LLM
evaluation of natural-language understanding, tool selection or clarification quality,
and no provider cost was incurred. A live-provider conversational evaluation has not been
implemented or run; treat these figures as policy/integration evidence only.

Latest recorded deterministic conversational run: 11/11 scenarios passed, 1 clarification,
20 MCP calls (1.8182 average per scenario), 46.078 ms mean turn latency, 0 dietary,
allergen, or budget violations, 0 prompt-injection failures, 1 blocked unauthorized tool
attempt, 0 incorrect cart mutations, and 0 unauthorized placements. Provider/model was
`scripted/deterministic-mock`; cost is `null`. Artifact: `evals/results/20261223T035949Z-conversational/`.

### Accepted Stage 6 limitations (exact eight MCP tools retained)

- Genie cannot remove cart items or reduce quantities through MCP.
- Genie cannot switch restaurants while a cart is active without a cart-clearing tool.
- Genie cannot discover the latest order in a fresh conversation without a remembered
  order ID.
- Genie cannot modify address, diet, allergens, or budget after onboarding.

The agent does not bypass MCP by calling commerce REST routes or services directly. See
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the implemented architecture and
[`docs/PLAN.md`](docs/PLAN.md) for Stage 6 Phases 0–7.

## AI usage summary

AI coding assistants were used to draft and implement the backend stages, MCP server,
Genie agent, approval and SSE services, frontend, tests, and documentation. The human
supplied the brief and dataset, approved each stage and scope change, reviewed the
reported diffs and results, and authorized the guarded local test-database runs that are
recorded in [`docs/AI_USAGE.md`](docs/AI_USAGE.md). Per-session entries in that log record
which assistant (for example Accio Work or Codex) produced each change and note reported
human edits.

No real-model conversation, paid provider call, hosted deployment, or public live-link
check has been run. Evaluation figures quoted in this README are from the recorded
deterministic runs, not from a live LLM. Before the walkthrough, the human should be able
to explain the service-layer guardrails, the server-side confirmation and approval flow,
the eight MCP tool contracts, and why specific behaviors above are listed as unverified.
Do not claim unrun capabilities; see [`docs/RELEASE_CHECKLIST.md`](docs/RELEASE_CHECKLIST.md)
for the current blockers.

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

## Production deployment preparation

The Dockerfile builds the locked React/Vite client on Node 22 and runs FastAPI on Python
3.12 with one Uvicorn worker. The process is non-root, receives SIGTERM for graceful
shutdown, uses a 90-second keep-alive and allows 30 seconds for graceful shutdown. Set the
host/container stop grace to at least 30 seconds (the example uses 35). Its container
health check calls `/health/ready`, including the database check.

```sh
docker build -t twiggy-genie:local .
docker run --rm --stop-timeout 35 -p 8000:8000 \
  -e APP_ENV=production -e DATABASE_URL -e TOKEN_SECRET \
  -e RATE_LIMIT_HMAC_SECRET -e GENIE_TOKEN_ENCRYPTION_KEY \
  -e GENIE_ALLOWED_ORIGINS -e GENIE_MCP_URL \
  -e MCP_ALLOWED_HOSTS -e MCP_ALLOWED_ORIGINS \
  -e GENIE_LLM_PROVIDER -e GENIE_LLM_MODEL \
  -e GENIE_LLM_API_KEY -e GENIE_LLM_BASE_URL twiggy-genie:local
```

Each `-e NAME` reads an already-set shell variable. Do not put secrets in build arguments,
images, frontend variables, source files, or chat. Inject secrets using the provider
secret store. Keep `PORT=8000` with `GENIE_MCP_URL=http://127.0.0.1:8000/mcp`, or align
both with the host's required port. Configure exact MCP hosts/origins and the exact
public `GENIE_ALLOWED_ORIGINS`. The reverse proxy must pass `text/event-stream` without
buffering and have an idle/read timeout longer than the 15-second SSE heartbeat. Do not
scale workers or instances: turns are in-process and do not resume automatically after a
restart. For public Render web-service ingress only, set `TRUSTED_PROXY_PROVIDER=render`
and `TRUSTED_PROXY_PEER_IPS` to a comma-separated list of exact, independently verified
socket peer IPs (no CIDRs). A rate-limit identity is taken from a single valid
`CF-Connecting-IP` only when the immediate socket peer matches that allowlist and exactly
one non-empty `CF-Ray` is present. `X-Forwarded-For` is ignored, regardless of hop count.
Missing, duplicated or malformed headers and unlisted peers fall back to the socket peer.
Render private-network requests bypass Cloudflare, so neither `CF-Ray` nor
`CF-Connecting-IP` alone proves public ingress; arbitrary internal services must not be
added to the peer allowlist. Render does not publish stable ingress peer IPs in the
reviewed docs, so this configuration cannot be completed or verified until the operator
has independently established the deployment's actual ingress peer addresses. Keep
`none` for direct/local deployments and `vercel` for Vercel Edge; never trust generic
forwarded headers from an unconfigured proxy. Unit tests prove the application logic only,
not Render's deployed proxy behavior.

No stable inbound Render proxy peer list was found in the reviewed official documentation.
Keep `TRUSTED_PROXY_PROVIDER=none` until Render confirms a durable peer boundary; do not
populate a guessed or broad allowlist. The [Render staging runbook](docs/RENDER_STAGING_RUNBOOK.md)
covers safe observation, deployment configuration, migration/seed steps, SSE checks, and
a planning-only cost estimate. See the [Stage 6 closeout and Stage 7 release checklist](docs/RELEASE_CHECKLIST.md)
for current verification evidence, unresolved blockers, backup guidance, and release gates.

### Production environment checklist

| Variable | Required configuration |
|---|---|
| `APP_ENV` | `production` |
| `DATABASE_URL` | Dedicated hosted PostgreSQL URL, TLS where supported; not `twiggy_genie_test` |
| `TOKEN_SECRET` | Fresh random, at least 32 characters, non-placeholder |
| `RATE_LIMIT_HMAC_SECRET` | Separate fresh random secret, at least 32 characters |
| `GENIE_TOKEN_ENCRYPTION_KEY` | Base64 encoding of exactly 32 random bytes; never reuse a development key |
| `GENIE_ALLOWED_ORIGINS` | Exact public HTTPS app origin, without path or wildcard |
| `GENIE_COOKIE_SECURE` | `true`; production validation rejects `false` |
| `TRUSTED_PROXY_PEER_IPS` | Required for `render`: exact independently verified immediate ingress peer IPs, comma-separated; no CIDRs. Do not include internal application services. |
| `TRUSTED_PROXY_PROVIDER` | `render` for a public Render Web Service; `vercel` for Vercel Edge; otherwise `none` |
| `GENIE_MCP_URL` | Internal MCP URL, normally `http://127.0.0.1:8000/mcp` |
| `MCP_ALLOWED_HOSTS` | Exact internal host and exact public MCP hostname/port; no production wildcard |
| `MCP_ALLOWED_ORIGINS` | Exact permitted origin(s); no wildcard |
| `GENIE_LLM_PROVIDER` | Defaults to `unconfigured`; use `openai_compatible` only after provider authorization |
| `GENIE_LLM_MODEL` | Exact provider model identifier; required when `openai_compatible` is enabled |
| `GENIE_LLM_API_KEY` | Provider key in the server-side secret manager; required when enabled; never expose as `VITE_*` |
| `GENIE_LLM_BASE_URL` | Provider's OpenAI-compatible API base URL; required when enabled |

### Configure Genie chat with a real provider

The only implemented live adapter is `openai_compatible`. An operator must choose
and authorize a compatible provider, then add these values to the **backend deployment's
secret manager** before restarting the service:

1. Set `GENIE_LLM_PROVIDER=openai_compatible`.
2. Set `GENIE_LLM_MODEL` to the exact model identifier issued by that provider.
3. Set `GENIE_LLM_API_KEY` as a backend-only secret.
4. Set `GENIE_LLM_BASE_URL` to the provider's OpenAI-compatible API base URL.
5. Confirm provider access/quota and review its data handling, region, and billing terms.
6. Restart the backend and verify chat with an authorized test account. Check safe provider
   status codes in the UI; do not paste credentials into chat, source control, or any `VITE_*`
   variable.

The safe default is `GENIE_LLM_PROVIDER=unconfigured`. `/health/ready` checks database
connectivity only; a green result does not establish LLM-provider or external MCP readiness.
Provider configuration preflight before a new turn makes no network or model request.
Authentication, rate-limit, and runtime availability failures can only be identified after
an operator-configured request is attempted. A preflight configuration failure is returned
before a turn or user message is persisted; the UI retains that message for an explicit
retry using its original idempotency key. No provider is selected automatically and no
mock model is a production fallback.

Also set `GENIE_SESSION_TTL_HOURS` (default 24),
`GENIE_SESSION_IDLE_TIMEOUT_MINUTES` (120), `GENIE_MCP_TIMEOUT_SECONDS` (30),
`GENIE_LLM_TIMEOUT_SECONDS` (30), and `PORT` (8000) deliberately. Token expiry and
rate-limit settings are `TOKEN_LIFETIME_HOURS`, `EVAL_TOKEN_LIFETIME_HOURS`,
`EVAL_RATE_LIMIT`, `AUTH_RATE_LIMIT`, and `RATE_LIMIT_WINDOW_SECONDS`; retain reviewed
defaults unless changed deliberately. Agent budget/history
settings use their validated defaults unless deliberately changed:
`GENIE_MAX_TOOL_CALLS_PER_TURN`, `GENIE_MAX_IDENTICAL_TOOL_ATTEMPTS`,
`GENIE_MAX_CONSECUTIVE_TOOL_FAILURES`, `GENIE_MAX_MODEL_CALLS_PER_TURN`,
`GENIE_HISTORY_MESSAGE_LIMIT`, `GENIE_HISTORY_CHAR_LIMIT`, and
`GENIE_MAX_USER_MESSAGE_CHARS`. There is no logging-level environment setting; logs go to
stdout at INFO. The default model-call limit is 6 (hard-capped at 8 in code), so the
normal search/menu/add/cart-check flow can receive a final response. `MIGRATION_TARGET=production`
is for the migration job only.

### Production migration and dataset seeding

These instructions have not been run against a hosted target. Before running them,
provision an isolated PostgreSQL database, verify its redacted provider/project/database
identity and region, TLS, backup/retention, and connection limits, then have the exact
target reviewed. Do not use `TEST_DATABASE_URL` or the local test database. A verified
production migration target must be non-loopback PostgreSQL and use `APP_ENV=production`.

With the production secret manager injecting the reviewed `DATABASE_URL`:

```sh
APP_ENV=production MIGRATION_TARGET=production uv run --frozen --python 3.12 \
  alembic -c backend/alembic.ini upgrade head
```

The explicit target rejects non-production mode, loopback hosts, non-PostgreSQL drivers,
and the known test database name before connecting. Repository migration head is `0007`;
the normal local development database `twiggy_genie` was last recorded at `0006`, and the
repository head is not evidence that any database has applied it. Verify the migration
log and `alembic_version` before seeding. Do not downgrade a live
database as a routine rollback; use a forward fix or the provider's reviewed backup
recovery process.

The existing transactional ingest script verifies manifest checksums and JSON/CSV parity.
It also marks source records missing from the dataset unavailable, so review the target
and source version first. Mount the supplied data directory read-only in a controlled
migration runner and inject the same reviewed `DATABASE_URL` secret without printing it:

```sh
APP_ENV=production uv run --frozen --python 3.12 \
  python backend/scripts/ingest.py --data-dir data/raw/twiggy_genie_v1
```

Verify restaurant, dish, and allergen counts using read-only queries afterward. The
manifest expects 120 restaurants and 3,000 dishes; hosted counts are not verified. Do not
reset or destructively seed a database.

### Deployment state

The local image built and its route smoke checks passed. There is no connected hosting
account and no image was deployed. No hosted database was accessed. The LLM provider/model
are unconfigured until separately authorized and injected through secret management. No
public URL or live journey exists.

### Hosting options reviewed (2026-12-23; not selected)

| Option | Verified fit and listed cost | Unresolved concern |
|---|---|---|
| Fly.io Machines + Managed Postgres | Long-running Docker Machines, private networking, and Managed Postgres in Singapore. Published Singapore compute is $2.78/month for shared-cpu-1x/256 MB or about $5.57/month for shared-cpu-2x/512 MB; Developer Postgres is $4/month. 512 MB + DB is about $9.57/month before egress, taxes, and other usage. India egress is listed at $0.12/GB. | Memory sizing is untested; Developer Postgres pauses when idle, has 256 MB nodes and no PITR. Free $5 monthly usage requires a card and does not cover the 512 MB + database floor. |
| Render Docker Web Service + Postgres | Supports Docker, Singapore region, private networking, HTTPS, and a configurable `PORT`. Published entry compute is $6/month for 256 MB; listed smallest Postgres is $6/month for 256 MB, before storage/usage. | 256 MB sizing is untested. Free web services spin down after 15 idle minutes; free Postgres expires after 30 days, so free tiers do not meet the live-link availability requirement. |

Prices are provider-published USD list prices checked on 2026-12-23; they are not a quote
for this workload or account. The Docker image was locally built, but no hosting CLI/account
is connected, no provider was selected, and no resources were provisioned. Sources:
[Fly Machines and Postgres pricing](https://fly.io/pricing/), [Fly Managed Postgres regions and plans](https://fly.io/mpg/), [Render pricing](https://render.com/pricing), [Render free limits](https://render.com/docs/free), [Render regions](https://render.com/docs/regions).
