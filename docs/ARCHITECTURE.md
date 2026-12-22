# TwiggyCore Architecture

TwiggyCore is a FastAPI and PostgreSQL backend for the Twiggy Genie food-ordering
assistant. Business rules and guardrails live in the service layer so the REST API and
the MCP server share one implementation.

## Request flow (Stage 5 MCP)

```mermaid
flowchart LR
    C[MCP Client] -->|Streamable HTTP POST/GET/DELETE /mcp<br/>Authorization: Bearer token| MW[Pure ASGI Bearer Middleware]
    MW -->|"Missing / invalid / revoked / expired / inactive: HTTP 401"| E[Unauthorized JSON]
    MW -->|"token_hash lookup + status checks via shared services/auth.py"| A[Authenticated User Context<br/>ContextVar user_id]
    A --> T[MCP Tool<br/>thin typed wrapper]
    T --> S[Existing Service Layer<br/>restaurants / carts / orders]
    S --> DB[(PostgreSQL / SQLAlchemy)]
    T -->|"CommerceError 4xx → CallToolResult is_error=true structured_content"| C
    S -.->|"Stage 3/4 guardrails: profile, diet, allergens, availability,<br/>budget, confirmation, idempotency, ownership"| DB
```

### Components

- **FastAPI app (`backend/app/main.py`)**: registers existing REST routers first, then
  mounts the MCP Streamable HTTP app at `/` so the SDK's internal `/mcp` route is the
  exact public endpoint. Existing REST endpoints and error envelopes are unchanged.
- **Host lifespan**: enters `mcp.session_manager.run()` using a fresh `MCPServer`
  instance per application lifespan (via `backend/app/mcp_server/server.py::MCPAppHolder`).
  This supports clean production startup/shutdown and repeated app lifecycles in tests.
- **Bearer middleware (`backend/app/mcp_server/middleware.py`)**: pure ASGI middleware
  intercepts `/mcp` and `/mcp/*` only. It parses `Authorization: Bearer`, validates via
  `backend/app/services/auth.py::authenticate_bearer_token` using its own short-lived
  session, sets a `ContextVar` with the token-derived user identity, and resets it in
  `finally`. Invalid requests receive HTTP 401 with `WWW-Authenticate: Bearer` before MCP
  protocol processing. It never logs raw tokens/Authorization headers.
- **Runtime/session factory (`backend/app/mcp_server/runtime.py`)**: production uses
  `SessionLocal`; tests inject an SQLite test session factory or the guarded PostgreSQL
  `twiggy_genie_test` session factory. Every MCP request uses its own session; sessions
  are always closed; service functions keep their commit/rollback ownership.
- **MCP server/tools (`backend/app/mcp_server/server.py`, `tools/`)**: official Python
  SDK `mcp==2.4.0`, `MCPServer`, `streamable_http_app(stateless_http=True, ...)`.
  Exactly eight tools wrap existing services; no SQL or commerce logic is duplicated in
  the MCP layer. Inputs use strict Pydantic/Annotated constraints.
- **Output schemas (`backend/app/mcp_server/schemas.py`)**: every tool declares an
  object-rooted `outputSchema` that is a Pydantic `RootModel` union of its typed success
  model and the shared `ToolErrorEnvelope` (`{"error":{"code","message","details"}}`).
  Success payloads keep their existing shape; structured business errors use the error
  branch and are returned with `isError=true`. Keeping the schema root `type: object`
  avoids the SDK's legacy `{"result": ...}` wrapping and lets schema-validating clients
  (including MCP Inspector CLI 2.20.0) validate both success and error `structuredContent`
  against the declared schema.
- **Error mapping (`backend/app/mcp_server/errors.py`)**: expected 4xx `CommerceError`
  results become `CallToolResult(is_error=True, content=[...], structured_content={
  "error": {"code", "message", "details"}})`, conforming to the declared output schema.
  Authentication failures stay HTTP 401. 5xx/unexpected failures return a schema-valid
  generic `INTERNAL_ERROR` result and log only safe server-side diagnostics.
- **Transport security (`backend/app/mcp_server/server.py`, `core/config.py`)**:
  `TransportSecuritySettings` keeps DNS-rebinding protection enabled. Allowed hosts and
  origins come from `MCP_ALLOWED_HOSTS` and `MCP_ALLOWED_ORIGINS` (comma-separated);
  wildcard host/origin entries are rejected, and `:*` port wildcards are accepted only
  for loopback local development entries. Non-loopback production hosts/origins must be
  exact approved values. Defaults are loopback-only for local development. `.env.example`
  contains placeholders only.

### Order safety boundary

The MCP layer is intentionally a thin transport/serialization/authentication adapter.
All pricing from database values, diet/allergen checks, cart locking, confirmation
expiry/consumption, budget enforcement, high-value acknowledgement, idempotent replay,
ownership filtering, and order lifecycle rules remain in the Stage 3/4 services and
existing database constraints.

### Order approval workflow

`preview_order` creates a confirmation and returns an order summary; it never places an
order. The calling assistant/client must show that summary and obtain the customer's
explicit approval before calling `place_order`. `acknowledge_high_value` must be `true`
only when the customer explicitly agrees to an order total above Rs 2,000 (200000 paise).
The tools never set this flag automatically and never combine preview and placement.

### Deliberate Stage 5 choices

- **Stateless HTTP** (`stateless_http=True`): Twiggy tools do not use server-initiated
  elicitation, sampling, roots, notifications, or progress streams; stateless operation
  avoids sticky sessions/multi-worker in-memory session dependencies.
- **No SDK OAuth/TokenVerifier**: existing opaque database-backed bearer tokens are
  validated by the shared auth helper; no OAuth authorization server/discovery is
  advertised.
- **No `Resolve` identity dependency**: avoids multi-round-trip per-process
  `request_state` sealing; sync tools read the ContextVar set by middleware (verified
  with SDK 2.4.0).
- **Verification status**: MCP Inspector CLI 2.20.0 over Streamable HTTP was run against
  a temporary local SQLite-backed server; all eight tools' success outputs validated
  against their declared schemas and representative structured business errors (including
  `INTERNAL_ERROR`) were shown with `isError=true` and no schema-validation failure. The
  Inspector browser UI and live Vercel deployment remain unverified. Automated tests
  exercise the production app over a real loopback uvicorn server with the official MCP
  client.

### Existing REST architecture (Stages 1–4)

- **Stage 1**: dataset ingestion (`backend/scripts/ingest.py`) populates
  `restaurants`, `dishes`, `dish_allergens`; untrusted display text is sanitized and
  restaurant descriptions are never exposed in API responses.
- **Stage 2**: argon2 password auth, database-backed bearer tokens (SHA-256 hashes at
  rest), user profiles with diet/allergen preferences, budget and city-centre
  coordinates.
- **Stage 3**: deterministic restaurant search, menus, cart with one-restaurant rule,
  profile budget, allergen/diet guardrails, deterministic ETA and structured
  `CommerceError` responses.
- **Stage 4**: preview/confirmation with canonical hashed cart+destination snapshot,
  15-minute single-consumption confirmation, atomic order placement with idempotent
  replay, high-value acknowledgement above Rs 2,000, immutable item snapshots, call-driven
  lifecycle and cancellation rules. Migration head is `0004`; Stage 5 adds no migration.
