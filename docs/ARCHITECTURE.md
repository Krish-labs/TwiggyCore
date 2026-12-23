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
  Inspector browser UI and any deployed endpoint remain unverified. Automated tests
  exercise the production app over a real loopback uvicorn server with the official MCP
  client.

### Stage 6 Genie architecture (Phases 0–4 implementation)

```mermaid
flowchart LR
    B[React + Vite Browser] -->|HTTPS + HttpOnly session cookie| BFF[FastAPI Genie BFF<br/>session/auth, conversation state,<br/>approval gate, SSE]
    BFF -->|idempotent turn + persisted SSE events| A[LangGraph Genie agent]
    A -->|Official Python mcp.Client<br/>Streamable HTTP + server-side bearer token| M[Existing TwiggyCore /mcp]
    M --> T[Exactly eight Stage 5 tools]
    T --> S[Existing Stage 3/4 commerce services]
    BFF -->|explicit approval only| P[Durable approval service]
    P -->|official mcp.Client place_order| M
    S --> DB[(PostgreSQL)]
    BFF --> DB
    P --> DB
```

- **Frontend:** `frontend/` is a React + Vite + strict TypeScript static app. It calls only
  the Genie BFF, uses same-origin relative `/api` by default, and contains no Twiggy bearer
  credentials. Vite proxies `/api` to local FastAPI during development.
- **Backend/BFF:** existing FastAPI application; browser holds only an opaque HttpOnly
  Secure SameSite session cookie; Twiggy bearer token, model API key, and raw confirmation
  IDs remain server-side; CSRF/Origin checks are required for state-changing routes.
- **Agent:** `backend/app/agents/` builds a bounded LangGraph StateGraph with state
  construction, model request, tool policy/schema validation, MCP execution, and final
  response nodes. Conditional routing returns final text, executes allowlisted tools, or
  stops on model/tool limits. A provider-independent adapter supports a scripted model
  and an OpenAI-compatible HTTP provider; the default provider is unconfigured. Limits:
  8 MCP calls/turn, 2 identical attempts, 3 consecutive failures, bounded model calls,
  no automatic retry of mutations. The trusted prompt allows at most one clarification.
- **MCP integration:** official `mcp.Client`, tools discovered through `tools/list`, exact
  eight-tool allowlist, schema validation before calls, and one per-turn client lifecycle.
  HTTP auth failures use a status captured in the `httpx2` auth response flow because MCP
  2.4.0 maps non-2xx responses to generic protocol errors. No REST/service fallback exists.
- **Order placement boundary:** `place_order` remains permanently absent from model tool
  registration and blocked in graph policy. The trusted approval service alone calls it
  through the official MCP client after authenticated user approval. Preview results are
  intercepted before model state; the Stage 4 confirmation is AES-256-GCM encrypted with
  fresh nonce and AAD bound to pending-order, user, and conversation IDs. Only a safe
  summary and opaque pending-order UUID reach the model/browser. Stage 4 remains authoritative
  for cart, destination, price, expiry, and confirmation validation.
- **Approval state:** migration `0006` persists pending order state, timestamps, hashes,
  and placement outcomes. Orders at or below ₹2,000 place after explicit approval. Orders
  above ₹2,000 require a separate authenticated high-value acknowledgement. Rejection
  blocks local placement; Stage 4 has no unused-confirmation revocation tool, so the
  underlying confirmation remains unusable through Genie and expires normally.
- **Turn execution and SSE:** each message requires a per-user idempotency key. A unique
  durable turn stores request hash and final safe result; same-key retries replay or attach
  to existing events and never rerun tools. Tool intents are committed before MCP calls;
  safe outcomes are committed afterward. A stale in-flight mutation is marked
  `OUTCOME_UNKNOWN`, with no automatic retry. Events are persisted before delivery and use
  unique monotonically increasing per-conversation sequences and stable SSE IDs. Reconnect
  uses the same POST and idempotency key plus `Last-Event-ID` to replay later events.
  Browser disconnect does not cancel a possible mutation; the task continues in-process.
  Process restart leaves a turn pending until stale recovery marks uncertain mutations
  `OUTCOME_UNKNOWN` after ten minutes. There is no distributed job runner or automatic
  reconciliation of an uncertain Stage 4 placement.
- **Streaming:** the POST stream is consumed with authenticated Fetch/ReadableStream. The
  OpenAI-compatible adapter forwards actual provider deltas; providers without streaming
  use a single completed-text delta, not fabricated chunks. Scripted tests can provide
  deterministic chunks. Tool calls and results are separate safe events; internal graph
  state and reasoning are never serialized.
- **Session/persistence:** `POST /api/genie/conversations/{id}/messages` authenticates the
  cookie session, decrypts the associated token for that turn, loads bounded owner-scoped
  history and profile, runs the graph, and persists one user message, one assistant
  message, and safe events. The raw bearer token stays in the per-turn MCP auth object.
  The model receives only whether a delivery address is saved, never the full address;
  confirmation IDs are also removed before model context and persistence.
- **Evaluation:** Phase 1 direct-MCP baseline remains unchanged. A separate deterministic
  conversational mode runs eleven scripted scenarios through the Genie BFF service and real
  local MCP transport. It checks policy/tool flow, persistence, cart constraints, injection
  resistance, and unauthorized placement. It does not measure live LLM quality; no paid
  calls occur by default.
- **Deferred:** deployment, live-provider conversational evaluation, and human MCP
  Inspector browser evidence. The frontend has been built and its onboarding layout was
  inspected in a local browser; a full browser flow against a configured live BFF/model
  has not been exercised.
- **Accepted limitations (exact eight tools retained):** no MCP cart item removal or
  quantity reduction, no cart-clearing/restaurant switch while active, no MCP latest-order
  discovery in a fresh conversation, and no profile edits after onboarding.

### Evaluation harness (Phase 1 baseline and Phase 3 deterministic Genie mode)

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
- **Separate modes:** `direct_mcp_baseline` preserves its historical deterministic MCP
  results. `conversational_genie` uses a scripted deterministic model, persisted Genie
  session/conversation services, the LangGraph agent, and real local MCP. It reports
  scenario success, clarifications, MCP calls, latency, dietary/allergen/budget violations,
  injection resistance, unauthorized tool/placement attempts, cart mutations, and model
  identity. Live provider cost is `null` unless a future metered live-provider runner is
  explicitly implemented and used; this deterministic runner performs no paid calls.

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
  read/append. The authenticated message route accepts user text and invokes the agent;
  it cannot fabricate assistant/tool messages or events. Sensitive event payload keys are
  rejected by the internal service.
- **Endpoints:** `POST /api/genie/session/{demo,register,login,logout}`,
  `GET /api/genie/session`, `POST/GET /api/genie/conversations`,
  `GET /api/genie/conversations/{id}`, `GET .../{id}/messages`, `GET .../{id}/events`.
  Existing `/api/v1/auth/*`, `/api/eval/token`, commerce, orders, and `/mcp` routes remain
  unchanged (route handlers now call the shared `accounts` service).
- **Migration:** `0005` adds the four Phase 2 Genie tables; `0006` adds durable turns,
  tool execution records, and pending approvals. Only guarded local `twiggy_genie_test`
  was migrated. Revision `0006` was applied and downgrade/re-upgrade verified.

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

### Phase 5 browser client

- **Session and CSRF:** the browser sends `credentials: "include"`; the Genie session
  remains an HttpOnly cookie. The returned CSRF value is held in app memory and sent as
  `X-Genie-CSRF` only for state-changing BFF requests. Demo/register/login use the existing
  `X-Genie-Request: 1` bootstrap header. The UI never receives a Twiggy bearer token.
  Pending-order GET requires CSRF and validates Origin when supplied; for same-origin GETs
  without Origin it validates an allowed Referer or same-origin Fetch Metadata, as browsers
  normally omit Origin on same-origin GET requests.
- **Streaming:** the client POSTs to the existing `/messages/stream` route with the same
  `Idempotency-Key` for reconnects, plus `Last-Event-ID` after a disconnect. Its SSE parser
  handles chunk boundaries, CRLF, multiple `data` lines, comments, final events, and
  malformed JSON. Event IDs are deduplicated. It never resubmits with a new key when
  reconnecting. There is no Stop button because the BFF has no cancellation endpoint.
- **Grounded cards and cart:** Phase 5 adds sanitized `result` payloads to existing
  `tool_call_completed` events for `search_restaurants` and `get_menu`, and the sanitized
  tool result as the `cart` property of `cart_updated` for `add_to_cart` and `view_cart`.
  These are persisted BFF events; Stage 5 MCP tools and schemas are unchanged. The browser
  renders values only when supplied by these responses and does not calculate authoritative
  totals.
- **Approval:** preview IDs are opaque pending-order IDs from the BFF. One action is shown
  for orders at or below ₹2,000. Above ₹2,000, server state advances from approval to a
  separately activated acknowledgement; the UI never combines them. Unknown outcomes have
  no retry control. Rejecting a preview does not imply the underlying Stage 4 confirmation
  has been revoked.
- **Hosting:** deploy the static build and FastAPI behind one origin where practical, with
  `/api/*` proxied to the long-lived BFF. Configure exact production
  `GENIE_ALLOWED_ORIGINS` and secure cookies server-side. A proxy must support long-lived
  POST SSE responses and avoid buffering. Because workers are in-process, do not distribute
  one turn across stateless backend workers without sticky routing; a process restart still
  does not resume work. The production Dockerfile builds the React/Vite assets into the
  Python image and starts one Uvicorn worker. FastAPI registers its guarded GET SPA fallback
  after every existing router and immediately before the existing root-mounted MCP app.
  The fallback declines `/mcp`, `/api/*`, `/health/*`, `/docs`, `/openapi.json`, and `/redoc`,
  so normal API routes and the SDK's GET/POST MCP transport remain in control. Dotted
  missing assets return 404; extensionless frontend paths receive `index.html`. Provider,
  proxy behavior, public URL, and production database remain unverified.

### Production process and operations

- **Build:** `Dockerfile` uses Node 22 with `npm ci` for the locked frontend production
  bundle, Python 3.12 with `uv sync --frozen --no-dev`, and a non-root runtime user. The
  image has no dataset or secrets. `PORT` defaults to 8000 and must match `GENIE_MCP_URL`
  for the local official MCP client connection.
- **Process:** the exec-form shell command replaces itself with Uvicorn, uses exactly one
  worker, 90-second keep-alive, and 30-second graceful-shutdown timeout. The `SIGTERM`
  container stop signal allows Uvicorn to drain requests; the host stop grace must be at
  least 30 seconds. `/health/ready` is used for the
  container health check and queries PostgreSQL; `/health/live` remains a process-only
  signal. Do not add replicas while SSE turns remain in-process.
- **Streaming proxy:** the BFF already sends `Cache-Control: no-cache, no-transform` and
  `X-Accel-Buffering: no`; the proxy must preserve those semantics, disable buffering, and
  set a read/idle timeout above the 15-second heartbeat. Local route tests cannot verify a
  production proxy. Disconnect/replay and `OUTCOME_UNKNOWN` limitations remain unchanged.
- **Proxy identity:** `TRUSTED_PROXY_PROVIDER` accepts `none`, `vercel`, or `render`.
  Render mode is restricted to public Render web-service ingress. It requires the
  immediate socket peer to match an exact IP in `TRUSTED_PROXY_PEER_IPS`, one non-empty
  `CF-Ray`, and exactly one syntactically valid `CF-Connecting-IP`. It never selects an
  `X-Forwarded-For` hop. Invalid/missing/duplicate headers and peers not on the allowlist
  use the socket peer. Render private-network requests bypass Cloudflare; because such a
  caller can fabricate both Cloudflare headers, `CF-Ray` alone is not an authenticated
  boundary and internal peers must not be allowlisted. No stable inbound peer list was
  found in the reviewed Render docs; keep the provider at `none` until Render confirms a
  durable peer boundary. Vercel retains its existing
  `X-Vercel-Forwarded-For`/`X-Real-IP` behavior, and `none` ignores forwarded headers. The
  app explicitly sets Secure cookies in production and does not need forwarded scheme
  headers to choose cookie security.
- **Migration:** Alembic now has an explicit `MIGRATION_TARGET=production` gate. It requires
  `APP_ENV=production`, a remote PostgreSQL URL, and rejects `twiggy_genie_test`. It does
  not verify ownership or region; an operator must independently confirm a redacted
  target identity and approval before running a migration. Current head is `0006`.
- **Dataset:** production seeding uses the existing `backend/scripts/ingest.py` only. Its
  input directory is mounted read-only; it verifies the manifest/checksums and JSON/CSV
  parity before its transactional upsert. Missing source rows are soft-deactivated, so
  operators must verify source/version and target before running it. No hosted seed or
  migration has been performed.
- **Model:** `GENIE_LLM_PROVIDER` defaults to `unconfigured`. Live Genie requires an
  explicitly selected OpenAI-compatible provider, model, base URL, and server-side API
  key. No paid calls or provider setup have been performed.
