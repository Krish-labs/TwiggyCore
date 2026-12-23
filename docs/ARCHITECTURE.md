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

### Stage 6 Genie architecture (Phase 0 approved; Phase 2 BFF implemented; agent/LLM/SSE/frontend not implemented)

```mermaid
flowchart LR
    B[React + Vite Browser] -->|HTTPS + HttpOnly session cookie| BFF[FastAPI Genie BFF<br/>session/auth, conversation state,<br/>approval gate, SSE]
    BFF -->|LangGraph StateGraph<br/>future Phase 3| A[Genie agent]
    A -->|Official Python mcp.Client<br/>Streamable HTTP + server-side bearer token| M[Existing TwiggyCore /mcp]
    M --> T[Exactly eight Stage 5 tools]
    T --> S[Existing Stage 3/4 commerce services]
    S --> DB[(PostgreSQL)]
```

- **Frontend:** React + Vite + TypeScript (static build; future Phase 5).
- **Backend/BFF:** existing FastAPI application; browser holds only an opaque HttpOnly
  Secure SameSite session cookie; Twiggy bearer token, model API key, and raw confirmation
  IDs remain server-side; CSRF/Origin checks are required for state-changing routes.
- **Agent:** LangGraph StateGraph with explicit states (input, interpretation,
  clarification, tool selection, execution, error recovery, cart review, preview,
  explicit approval, high-value acknowledgement, placement, final response); future
  Phase 3. Limits: 8 MCP tool calls/turn, 2 attempts per failing tool+args, 3 consecutive
  failures, no automatic retry of mutating operations, at most one clarification per turn.
- **MCP integration:** official `mcp.Client`, tools discovered through `tools/list`, exact
  eight-tool allowlist; fallback to REST/service calls is prohibited.
- **Approval boundary:** `preview_order` → displayed preview → explicit customer approval
  → `place_order`; raw confirmation IDs are stored server-side bound to user,
  conversation, preview revision, total, expiry, and high-value requirement; separate
  explicit high-value acknowledgement is required above Rs 2,000 and cannot be generated
  or inferred by the model. Stage 4 validation remains authoritative.
- **Provider/deployment direction:** provider-independent adapter; no provider/API key is
  configured yet; long-lived FastAPI service supporting SSE + static React/Vite frontend
  on Vercel or another static host; live hosting/SSE/reconnect compatibility is
  unverified.
- **Accepted limitations (exact eight tools retained):** no MCP cart item removal or
  quantity reduction, no cart-clearing/restaurant switch while active, no MCP latest-order
  discovery in a fresh conversation, and no profile edits after onboarding.

### Evaluation harness (Phase 1 implemented, direct MCP baseline only)

- `backend/app/evaluation/` contains typed models (`models.py`), fixture loading and
  isolated DB seeding (`fixtures.py`), declarative assertions (`assertions.py`),
  redaction/metrics/reporting (`reporting.py`), and the runner (`runner.py`).
- `backend/scripts/eval_mcp_baseline.py` runs deterministic scenarios through the real
  Stage 5 `/mcp` Streamable HTTP endpoint using the official `mcp.Client` against a
  disposable temporary SQLite database (outside the repository) seeded with the supplied
  dataset plus controlled `E_*` fixtures. `/api/eval/token` is called through the existing
  REST contract with an overridden isolated DB dependency; no production DB or migration
  is used.
- 40 supplied intents are represented; 9 are explicitly skipped for direct execution
  (clarification intents, dataset budget/high-value conflict, or missing deterministic
  dataset candidate). 15 deterministic fixtures live in
  `evals/fixtures/stage6_scenarios.json`. The runner verifies exact eight discovered tools,
  enforces a tool-call budget (default 8), models explicit/vague/none/high-value approval
  as an external test action, and observes actual cart/order state.
- Results are written under `evals/results/<run_id>/` (git-ignored except README and
  `.gitkeep`) with `config.json`, `raw.jsonl`, `summary.json`, and `summary.md`; tokens,
  confirmation IDs, addresses, and Authorization headers are redacted.
- **Direct MCP baseline vs future conversational evaluation:** direct baseline validates
  MCP/tool/backend behavior only. Natural-language understanding, tool-selection quality,
  clarification quality, and conversational task success are `NOT_APPLICABLE` until the
  Genie BFF/agent exists; provider cost is `null` in Phase 1.

### Genie BFF sessions and persistence (Phase 2 implemented)

- **Modules:** `backend/app/services/genie_crypto.py` (AES-256-GCM token custody),
  `backend/app/services/accounts.py` (shared eval/register/login/token/revocation logic),
  `backend/app/services/genie_sessions.py` (session creation/lookup/rotation/revocation),
  `backend/app/services/genie_conversations.py` (owner-scoped conversations/messages/
  events), `backend/app/api/genie_security.py` (cookie, Origin, CSRF, session
  dependencies), `backend/app/api/genie.py` (BFF routes), `backend/app/schemas/genie.py`
  (safe Pydantic responses), and `backend/app/models/genie.py` + migration
  `0005_genie_bff.py`.
- **Session boundary:** browser holds only `twiggy_genie_session` (opaque 256-bit random
  id, HttpOnly, SameSite=Lax, `Path=/api/genie`, no Domain, Secure in deployment, bounded
  Max-Age). PostgreSQL stores only the SHA-256 hash of the browser id, encrypted Twiggy
  bearer token (AES-256-GCM with fresh nonce and session/user AAD), CSRF token, timestamps
  and revocation state. `GET /api/genie/session` and bootstrap responses return safe
  profile/session fields and the CSRF token; never raw session id, bearer token, hash,
  ciphertext, nonce, or key.
- **Lifecycle:** absolute session expiry is fixed at creation; last activity is updated
  without extending expiry; idle timeout is checked separately. Expired, idle, revoked,
  inactive-user, revoked/expired-bearer-token, and corrupted-ciphertext sessions are
  rejected. Login/register/demo rotate an existing cookie session; `rotate_genie_session`
  revokes the old session; logout revokes Genie session + Twiggy `AuthToken` and clears
  the cookie idempotently.
- **CSRF/Origin:** `GENIE_ALLOWED_ORIGINS` exact allowlist (production rejects loopback/
  wildcards); state-changing POSTs require allowed Origin; unauthenticated
  demo/register/login require custom header `X-Genie-Request: 1`; authenticated
  state-changing routes require `X-Genie-CSRF` validated in constant time against the
  session row.
- **Persistence:** `genie_sessions`, `genie_conversations`, `genie_messages`,
  `genie_conversation_events` with UUID PK/FKs, unique session hash, unique
  `(conversation_id, sequence)` for messages/events, and ownership enforced on every
  read/append. Browser routes can create/list/get conversations and read messages/events
  only; message/event appends and sensitive-key rejection live in the internal service
  for future agent/tool use (no SSE/tool execution yet).
- **Endpoints:** `POST /api/genie/session/{demo,register,login,logout}`,
  `GET /api/genie/session`, `POST/GET /api/genie/conversations`,
  `GET /api/genie/conversations/{id}`, `GET .../{id}/messages`, `GET .../{id}/events`.
  Existing `/api/v1/auth/*`, `/api/eval/token`, commerce, orders, and `/mcp` routes remain
  unchanged (route handlers now call the shared `accounts` service).
- **Migration:** `0005` adds the four Genie tables; only guarded local
  `twiggy_genie_test` was upgraded/downgraded/re-upgraded for verification. Agent, LLM,
  SSE, approval execution, frontend, and deployment remain Phase 3–7 work.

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
  lifecycle and cancellation rules. Stage 5 adds no migration; Stage 6 Phase 2 raises the
  migration head to `0005` (`genie_sessions`, `genie_conversations`, `genie_messages`,
  `genie_conversation_events`).
