# Design decisions

## Stage 1

- **Injection scanner is heuristic audit metadata only.** The ingestion scanner
  normalizes Unicode, case, punctuation and spacing, then checks restaurant, dish
  and intent text for likely instruction overrides, role impersonation, secret
  requests, unauthorized tool/order instructions, confirmation bypasses and address
  changes. Original source text is preserved. Scanner misses do not make text trusted;
  runtime protections apply to all dataset text regardless of flags. The six known
  suspicious restaurant IDs remain flagged. This does not guarantee prompt-injection
  detection or prevention.

- **Money is stored as integer paise.** The source `price` is an integer number of
  rupees; the DB column is `dishes.price_paise` and ingestion computes
  `price_paise = price * 100`. Never floats for money.
- **`spice_level` accepts 0.** The dataset contains 430 dishes with `spice_level = 0`;
  the check constraint is `0 <= spice_level <= 5`. Values are preserved, not transformed.
- **`nonveg` is a dietary preference, not an exclusive filter.** A `nonveg` profile may
  select veg, egg and nonveg dishes (all dish types), subject only to allergen exclusion.
  If the original challenge brief (missing from the repo) defines `nonveg` as exclusive,
  restrict candidates to `veg_type = 'nonveg'`.
- **Quarantine design.** A dish whose allergen information is missing, null, malformed or
  unknown is stored with `is_quarantined = true` and a `quarantine_reason`; candidate
  queries exclude quarantined dishes. An explicit empty allergen list `[]` is valid.
- **Soft deactivation.** Records absent from a source snapshot are marked
  `source_available = false`; they are never deleted. Records that reappear are
  restored to `source_available = true`. Deactivation only runs after the complete
  source snapshot has been validated (fatal errors abort the whole import).
- **Manifest validation.** The manifest carries a version, expected counts
  (restaurants: 120, dishes: 3000) and sha256 checksums per file; mismatch fails the
  import.
- **CSV/JSON parity is fatal.** Any field mismatch between the CSV and JSON copies
  aborts the import.
- **Transactionality.** Fatal dataset integrity errors (duplicate ids, invalid required
  fields, broken references, invalid source structure) abort the entire import; a
  failed import leaves no partial data.
- **Index on dish_allergens.** `ix_dish_allergens_allergen_dish_id` on
  (allergen, dish_id) supports allergen-based filtering.
- **Check constraints.** `restaurants`: lat in [-90, 90], lng in [-180, 180], rating in [0, 5].
  `dishes`: veg_type in ('veg','egg','nonveg'), spice_level in [0, 5], price_paise >= 0,
  prep_minutes > 0, rating in [0, 5].
- **Injection handling.** The 6 restaurant records with injection text are flagged
  `suspicious = true` at ingestion; the description text is stored as data only and is
  never used for address, restaurant selection, pricing or confirmation logic.
- **Dependencies.** `psycopg2-binary` was added to `backend/requirements.txt` to connect
  SQLAlchemy to PostgreSQL (SQLAlchemy, alembic and pytest were already installed).

## Stage 2

- **Rate-limit attempts are all counted.** Every request increments the atomic
  PostgreSQL counter, including requests rejected after the configured limit is
  exceeded. This preserves visibility into repeated retries, but rejected
  attempts also cause database writes. The counter can therefore exceed the
  configured allowed-request limit; only requests with a returned count at or
  below the limit are allowed.
- **`GET /api/v1/me` allows valid unresolved allergens; ordering/readiness still fail closed.**
  Registration and `POST /api/eval/token` accept and persist unknown allergens with
  `resolution_status = "unresolved"` and no canonical matches, and `/api/v1/me` already
  serializes `resolution_status` and `canonical` per entry. Calling
  `require_resolved_allergens` inside `GET /api/v1/me` caused an unhandled `ValueError`
  (HTTP 500), preventing users from inspecting which allergen needs resolution.
  `/api/v1/me` now validates allergen-row consistency via `validate_allergen_records`
  (still failing closed with HTTP 500 on inconsistent rows) and returns valid unresolved
  entries with `resolution_status: "unresolved"` and `canonical: []`.
  `require_resolved_allergens()` preserves its fail-closed behavior for unresolved and
  inconsistent allergen rows while its implementation now delegates consistency checks to
  `validate_allergen_records()`. `backend/app/services/menu.py` (`validate_profile` /
  `get_candidate_dishes`) remains unchanged and continues to fail closed for
  recommendation/ordering.
  Alternative rejected: returning 409/422 from `/api/v1/me`, which hides the unresolved
  entry from the user's own profile view and is not required by `docs/BRIEF.md`.

## Stage 3

- **ETA formula (approved).** Haversine distance in kilometres (Earth radius 6371.0)
  between the profile coordinates and the restaurant coordinates; fixed travel speed of
  20 km/h; `travel_minutes = ceil(distance_km * 3)` using the unrounded distance;
  `eta_minutes = prep_minutes + travel_minutes`. Open hours are evaluated on the IST
  (`Asia/Kolkata`) clock; services accept an injectable `now`. Profile coordinates are
  the deterministic per-city-centre estimates stored at signup (`CITY_COORDINATES`), not
  the user's exact address. `distance_km` is returned rounded to 2 decimal places while
  travel minutes use the unrounded value.
- **Where prep time applies.** Menu dish ETA uses that dish's `prep_minutes`. Search and
  menu restaurant-level ETA use the minimum `prep_minutes` over the restaurant's
  available, non-quarantined, known-allergen dishes (the menu restaurant ETA is `null`
  if there are none). Cart item ETA uses the dish prep; cart ETA uses the maximum prep
  over items in the cart. The cart restaurant payload exposes distance/travel, not a
  single restaurant ETA.
- **Restaurant search.** Scoped to the profile city; excludes unavailable
  (`source_available=false`), closed, outside-open-hours and restaurants with no dish
  eligible for the profile. `vegetarian=true` means "has at least one available
  non-quarantined `veg_type='veg'` dish"; it is not an exclusive-vegetarian claim and
  dish eligibility remains governed by the profile. `cuisine` is case-insensitive exact.
  `max_price_band` validates 1-4 against `restaurants.price_band`. `min_rating` is
  inclusive 0-5. `max_eta_minutes` keeps rows with ETA at or below the value. Results
  are ordered rating descending then id ascending. The profile default budget is not a
  search filter. The service layer re-validates filter types/ranges for non-REST callers
  and raises 422 `INVALID_FILTER` with `{"field": ...}`; REST `Query` validation still
  returns the existing FastAPI 422 body first.
- **Menu.** Missing or `source_available=false` restaurants return 404
  `RESTAURANT_NOT_FOUND`. Closed or out-of-hours restaurants return 200 with
  `accepting_orders=false` and `closure_reason` (`temporarily_closed` /
  `outside_open_hours` / `invalid_open_hours`). Malformed `open_hours` fails closed as
  `invalid_open_hours` instead of raising: search excludes the restaurant, the menu is
  200 not accepting, and cart add/PATCH return 409 `RESTAURANT_CLOSED` with that
  reason. Ingest validates the `HH:MM-HH:MM` format. Cart views (see below) report
  `closure_reason: "unavailable"` when `source_available=false`. Dishes are filtered by
  diet and canonical allergen exclusions independently; quarantined, unavailable and
  unknown-allergen dishes are excluded. Cross-city menu retrieval and cart additions
  are allowed; responses always carry the restaurant's city and ETA is computed from
  the profile coordinates.
- **Cart model.** `carts` has an independent UUID primary key (`cart_id` in responses;
  never `user_id`), a unique `user_id` foreign key (one cart per user) and a
  `restaurant_id` foreign key. `cart_items` has composite primary key
  (`cart_id`, `dish_id`), a quantity check of 1-99 and a `dish_id` index. No prices or
  names are stored: all lines, subtotal and total are recomputed from the database in
  integer paise. `total_paise == subtotal_paise` in Stage 3 (no fees).
- **Cart semantics.** Adding an existing dish increments its quantity. PATCH sets the
  absolute quantity. Removing the last item deletes the cart row. A second restaurant
  is rejected with `CART_RESTAURANT_MISMATCH`. Add and PATCH reject closed,
  out-of-hours or unavailable restaurants and dishes that are unavailable, quarantined,
  unknown-allergen, diet-conflicting or allergen-conflicting; PATCH requires the dish
  and restaurant to still be orderable, while DELETE is always available for cleanup.
  Budget is enforced on add and PATCH against `profile.default_budget_paise` using
  integer paise; a rejected mutation leaves the cart unchanged. Quantity is validated
  in the service layer with structured errors: a non-integer, boolean or value below 1
  returns 422 `INVALID_QUANTITY`; an add/PATCH quantity or increment past 99 returns
  409 `QUANTITY_LIMIT_EXCEEDED` (REST request-schema type/range violations still
  return the existing FastAPI 422 body first). DELETE refreshes `carts.updated_at`
  when other items remain; removing the last item deletes the cart row.
- **Unresolved and inconsistent profiles.** Search, menu, add and PATCH fail closed:
  unresolved allergen input returns 409 `PROFILE_ALLERGEN_UNRESOLVED`; inconsistent
  allergen rows or a missing profile return 500 `PROFILE_INCONSISTENT`. Viewing and
  deleting cart items use only basic profile fields, so cleanup remains possible with
  unresolved allergens.
- **Concurrency.** Every cart mutation serializes on the authenticated user's cart row.
  PATCH and DELETE load the cart with `SELECT ... FOR UPDATE` before validating or
  mutating. Add first reads only the dish's `restaurant_id` column (so no `Dish` entity
  is cached before the lock), runs a dialect upsert (`INSERT ... ON CONFLICT (user_id)
  DO NOTHING`) and locks the user's cart row with `SELECT ... FOR UPDATE`; restaurant/
  dish validation, quantity and budget checks then run under that lock, so a closure,
  quarantine or allergen change committed before the lock is honored. If a concurrent
  last-item DELETE removes the cart between the upsert (a no-op for an existing cart)
  and the lock, the upsert/lock pair is retried up to a bounded 5 attempts; exhaustion
  raises the defensive 500 `CART_INCONSISTENT`. Retries rely on PostgreSQL READ
  COMMITTED per-statement snapshots. Any error rolls the transaction back. PostgreSQL
  behavior is proven by concurrent tests (first-cart creation, different restaurants,
  validation under the lock, add-versus-delete-last-item); SQLite ignores `FOR UPDATE`
  and is used for unit/API tests.
- **Structured errors.** Only the six new endpoints use
  `{"detail": {"code", "message", "details"}}`; `details` carries IDs, codes/field
  names and numbers only. 404 codes: `RESTAURANT_NOT_FOUND`, `DISH_NOT_FOUND`,
  `CART_ITEM_NOT_FOUND`. 409 codes: `PROFILE_ALLERGEN_UNRESOLVED`, `RESTAURANT_CLOSED`,
  `RESTAURANT_UNAVAILABLE`, `DISH_UNAVAILABLE`, `DISH_QUARANTINED`,
  `UNKNOWN_ALLERGEN_DATA`, `DIET_CONFLICT`, `ALLERGEN_CONFLICT`,
  `CART_RESTAURANT_MISMATCH`, `BUDGET_EXCEEDED`, `QUANTITY_LIMIT_EXCEEDED`. 422
  service-layer guards for non-REST callers: `INVALID_QUANTITY`, `INVALID_FILTER`
  (REST request validation still returns the existing FastAPI 422 body first). 500:
  `PROFILE_INCONSISTENT` (and defensive `CART_INCONSISTENT` when a cart references a
  missing restaurant, or the cart row cannot be created and locked after the bounded
  retries under sustained concurrent deletion). Existing endpoint errors, including 401
  and FastAPI 422 bodies, are unchanged.
- **Untrusted dataset text.** No Stage 3 response includes restaurant descriptions.
  Restaurant names/cuisines and dish names pass through `sanitize_display_text`
  (Unicode NFKC, control/format characters replaced by spaces, whitespace collapsed,
  200-character cap; heuristic injection matches become `[withheld]`). The ingestion
  scanner moved to `backend/app/services/text_safety.py`; `backend/scripts/ingest.py`
  re-exports its names and does not restrict `__all__`, so audit behaviour and existing
  imports are unchanged.

## Stage 4 — Orders, confirmation and lifecycle

- **Schema and money.** Migration `0004` adds `order_confirmations`, `orders` and
  `order_items`. All money is integer paise (`BigInteger` totals/unit prices;
  `order_items.line_total_paise = unit_price_paise * quantity` check). Orders and items
  store immutable snapshots of sanitized names, quantities, unit prices, line totals,
  restaurant details, destination and ETA; order reads never join catalog tables for
  historical values. `status` is a string with a database check constraint
  (`PLACED`, `ACCEPTED`, `PREPARING`, `OUT_FOR_DELIVERY`, `DELIVERED`, `CANCELLED`)
  rather than a PostgreSQL enum.
- **Confirmation binding.** `preview_order` locks the user's cart row, revalidates
  restaurant/dish eligibility, recomputes prices/ETA from the database, and stores a
  SHA-256 confirmation token hash (raw token returned once; never stored/logged). The
  canonical v1 payload includes `cart_id`, `user_id`, `restaurant_id`, delivery
  snapshot, sorted dish items (id/quantity/unit price), item count and totals. Item
  ordering is removed by sorting `dish_id`; JSON uses `sort_keys=True`, compact
  separators and UTF-8. `cart_id` is both hashed and compared to the live cart UUID, so
  a cart deleted and recreated with identical contents is rejected with `CART_CHANGED`.
- **Delivery destination.** Preview snapshots profile city, exact address, and
  latitude/longitude as `Numeric(9,6)` values from the same single `load_orderable_profile`
  snapshot used for budget/allergen checks. Destination coordinates enter the hash as
  integer microdegrees derived with `Decimal` quantization (no floating-point
  serialization). Preview returns the destination. Placement re-reads the single
  profile snapshot and rejects any city/address/coordinate change with
  `DELIVERY_DETAILS_CHANGED` (only changed field names in details). Future profile
  mutation endpoints must take an appropriate profile-row lock.
- **Expiry and token semantics.** Confirmation TTL is 15 minutes. Expired means
  `now_utc >= expires_at`; timestamps are normalized to UTC to work identically on
  SQLite and PostgreSQL. Confirmation lookup is an ordinary indexed equality lookup on
  the SHA-256 digest; no constant-time/timing-hardening guarantee is claimed or
  relied upon. Security comes from high token entropy (`secrets.token_urlsafe(48)`) and
  hash-at-rest storage.
- **Budget.** Preview computes and stores
  `effective_budget_paise = min(profile.default_budget_paise, per_request_budget_paise)`
  (or the profile default when no per-request budget is supplied) and rejects totals
  above it. Placement enforces
  `min(confirmation.effective_budget_paise, current_profile.default_budget_paise)`:
  a profile decrease can tighten the cap, a profile increase can never widen it, and
  no request can silently raise the budget. Budget is not part of the cart hash so
  budget violations map to `BUDGET_EXCEEDED` rather than a generic cart-change error.
- **High-value orders.** Threshold is strictly above 200000 paise (₹2,000; exactly
  ₹2,000 does not require acknowledgement). Preview returns
  `requires_high_value_confirmation` and the threshold. `place_order` requires strict
  boolean `acknowledge_high_value=true` only when the revalidated total is above the
  threshold; otherwise 409 `HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED`. Acknowledgement is
  bound to the same user/confirmation/cart hash/total because it is checked after the
  hash/total/destination checks and persisted on the order with a timestamp; DB checks
  forbid a high-value order without acknowledgement.
- **Atomic placement and idempotency.** Lock order is confirmation row `FOR UPDATE`
  then cart row `FOR UPDATE`; all revalidation runs under that cart lock. A single
  transaction creates order + items, sets `consumed_at`, and deletes the cart. Unique
  `orders.confirmation_id` is the DB backstop against duplicate orders. Repeating
  placement with an already-consumed confirmation owned by the same user returns the
  existing order (`200`, current state) with no new order; replay is checked before
  expiry. Unknown/other-user confirmations return the same 404. Any error rolls back so
  confirmation remains unconsumed and cart/orders are untouched. Placement uses a
  single consistent profile snapshot (profile, budget, allergens and destination come
  from one `UserProfile` read) so mismatched budget/destination values cannot occur.
- **Lifecycle.** The simulator is call-driven: each `POST /orders/{order_id}/track`
  advances one state with `SELECT ... FOR UPDATE` on the order; terminal `DELIVERED`
  and `CANCELLED` are no-ops (`advanced=false`). Cancellation is permitted only in
  `PLACED` and `ACCEPTED`; `PREPARING`, `OUT_FOR_DELIVERY` and `DELIVERED` return 409
  `ORDER_NOT_CANCELLABLE`. Repeat cancel on `CANCELLED` returns 200 idempotently.
  Elapsed-time simulation was rejected for deterministic evaluation.
- **Order history and cleanup.** `orders.confirmation_id` uses `ondelete="RESTRICT"`
  (no cascade from confirmation to order); `orders.user_id` and
  `order_confirmations.user_id` are also `RESTRICT` to protect history. Consumed
  confirmations are retained for idempotency and audit. Only expired **unconsumed**
  confirmations (`consumed_at IS NULL AND expires_at <= now`) may be deleted by
  `purge_expired_confirmations` (offline maintenance helper, no HTTP route).
  `order_items.order_id` cascades with its order; catalog FKs are `RESTRICT`.
- **Isolation and errors.** All routes require bearer auth and derive `user_id` from
  the token; request schemas forbid extra fields (no client prices/totals/user IDs).
  Foreign/missing orders return `404 ORDER_NOT_FOUND`; foreign confirmations return
  `404 CONFIRMATION_NOT_FOUND`. New structured codes: `CART_EMPTY`,
  `DELIVERY_DETAILS_CHANGED`, `CONFIRMATION_NOT_FOUND`, `CONFIRMATION_EXPIRED`,
  `CART_CHANGED`, `PRICE_CHANGED`, `HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED`,
  `ORDER_NOT_FOUND`, `ORDER_NOT_CANCELLABLE`, plus Stage 3 validation codes and
  service-level 422 `INVALID_CONFIRMATION`/`INVALID_BUDGET`/`INVALID_PAGINATION`.
- **Catalog locking assumption.** Catalog ingestion is offline and no online catalog
  mutation endpoints exist. Placement locks only the cart/confirmation (and reads
  catalog rows inside the transaction); optional `FOR SHARE` was not added. If live
  catalog mutation endpoints are introduced, revisit row-share locking.
- **Local verification.** Migration `0004` was applied only to the guarded local
  `twiggy_genie_test` database (revision check updated to `0004`); Neon was untouched.

## Stage 5 — MCP server (Streamable HTTP)

- **SDK and transport.** Use official Python SDK `mcp==2.4.0` with v2 `MCPServer` and
  `mcp.streamable_http_app(stateless_http=True, transport_security=...)`. The SDK app is
  mounted at FastAPI root `/` after all existing routes, exposing the exact public
  endpoint `/mcp` (verified: `/mcp/` redirects 307 to `/mcp`; `/mcp/mcp` is 404). There
  is no ordinary FastAPI MCP route and no v1 `FastMCP` usage. Stage 5 adds no Alembic
  migration.
- **Lifecycle.** FastAPI lifespan enters/exits a fresh `MCPServer.session_manager.run()`
  per host app lifespan. `MCPAppHolder` rebuilds the MCP server/Streamable HTTP app per
  lifespan because the SDK session manager instance can only be run once; this supports
  clean production shutdown/restart and repeated test app lifecycles.
- **Shared authentication.** Extracted existing token checks into
  `backend/app/services/auth.py::authenticate_bearer_token`; `current_auth` delegates to
  it, preserving exact REST 401 behavior and `last_used_at` update semantics. Pure ASGI
  `BearerAuthMiddleware` authenticates every `/mcp` and `/mcp/*` request (initialize,
  tools/list, tools/call, GET, DELETE) before protocol processing, returns HTTP 401 with
  `WWW-Authenticate: Bearer` for missing/malformed/invalid/revoked/expired/inactive
  tokens, and stores only the token-derived `user_id` in a ContextVar reset in `finally`.
  Raw bearer tokens/Authorization headers are never logged or passed to tools. No OAuth
  discovery/TokenVerifier is introduced; client-supplied `user_id` or headers are never
  trusted.
- **Context propagation.** Verified with SDK 2.4.0 that ContextVar set by pure ASGI
  middleware reaches both async and synchronous MCP tools (sync tools execute in AnyIO
  worker threads). Production tools are synchronous thin wrappers; tool handlers fail
  closed if the ContextVar is missing. `Resolve` is not used for identity because it
  creates multi-round-trip `request_state` sealing complexity.
- **Sessions.** `backend/app/mcp_server/runtime.py::MCPRuntime` owns an injectable
  session factory (production `SessionLocal`; tests SQLite in-memory or guarded
  PostgreSQL `twiggy_genie_test`). Authentication middleware and each tool call open
  short-lived sessions and always close them; existing services retain commit/rollback
  ownership. No MCP test may fall back to `DATABASE_URL`.
- **Tool layer.** Exactly eight MCP tools: `search_restaurants`, `get_menu`,
  `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`,
  `cancel_order`. Handlers contain no SQL or commerce logic; they call existing Stage 3/4
  services with the token-derived user ID. `place_order` uses `place_order_outcome` to
  return `idempotent_replay`. Strict Annotated constraints reject bool-as-int, non-finite
  ratings, invalid ranges, overlong IDs; SDK may ignore undeclared extra arguments, so
  identity always comes from ContextVar (tested with `user_id` smuggling).
- **Output schema contract.** Each tool returns an object-rooted Pydantic `RootModel`
  union of its existing success model and a shared `ToolErrorEnvelope`
  (`{"error":{"code","message","details"}}`). Success payloads and field names are
  unchanged; expected business errors keep `isError=true` and now also validate against
  the tool's declared `outputSchema`. The root keeps `type: object` (via
  `json_schema_extra`) so SDK 2.4.0 does not wrap the schema or success structured content
  in a legacy `{"result": ...}` envelope. This was chosen over a success-only schema
  because MCP Inspector CLI 2.20.0 validates `structuredContent` against `outputSchema`
  even when `isError=true`; a schema-compatible union displays the actual business error
  code/message/details instead of a schema-validation failure. Error mapping stays
  centralized in `errors.py`; no tool defines its own error handling.
- **Order approval and high-value rules.** Tool descriptions state that preview never
  places an order, the calling assistant must display the summary and get explicit
  customer approval before `place_order`, and `acknowledge_high_value=true` only after
  explicit customer agreement above Rs 2,000 (200000 paise); MCP never auto-sets the flag.
- **Structured errors.** Expected 4xx `CommerceError` results are returned from typed
  tools as `CallToolResult(is_error=True, content=[TextContent(...)],
  structured_content={"error":{"code","message","details"}})` using existing codes and
  conforming to the tool's declared output schema. Authentication failures remain HTTP
  401; unexpected/5xx errors map to schema-valid generic `INTERNAL_ERROR` without
  SQL/tracebacks/tokens/secrets and log safe diagnostics.
- **Transport security.** `TransportSecuritySettings(enable_dns_rebinding_protection=True,
  allowed_hosts=settings.mcp_allowed_host_list, allowed_origins=settings.mcp_allowed_origin_list)`
  with comma-separated env settings. Defaults are loopback-only; wildcard host/origin
  entries and non-loopback `:*` port wildcards are rejected by settings validation
  (loopback `:*` remains allowed for local development). `.env.example` contains
  placeholders only; deployments must configure exact approved hosts/origins and never
  disable DNS-rebinding protection.
- **Stateless operation.** `stateless_http=True`; tools do not use elicitation, sampling,
  roots, server-initiated notifications or progress streams. Modern sessionless and
  legacy official clients were verified in Step 0; production tests use official
  `mcp.Client` over real loopback HTTP.
- **Inspector CLI verification.** MCP Inspector CLI 2.20.0 was run over Streamable HTTP
  against a temporary local SQLite-backed server. All eight tools' success results
  validated against their declared output schemas; representative business errors
  (`RESTAURANT_NOT_FOUND`, `DISH_NOT_FOUND`, `ALLERGEN_CONFLICT`, `BUDGET_EXCEEDED`,
  `CART_EMPTY`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`, `DELIVERY_DETAILS_CHANGED`,
  `HIGH_VALUE_ACKNOWLEDGEMENT_REQUIRED`, `ORDER_NOT_CANCELLABLE`, `INTERNAL_ERROR`)
  returned `isError=true` with visible code/message/details and no schema-validation
  failure. The Inspector browser UI and live Vercel deployment checks remain unchecked in
  `docs/PLAN.md`; automated tests use real loopback uvicorn + official client, not
  production deployment or Neon.

---

## Stage 6 — Genie AI agent (Phase 0 decisions and Phase 1 evaluation)

### Approved architecture (Phase 0; implementation deferred to later phases)

- **Application architecture.** Frontend: React + Vite + TypeScript. Backend: existing
  FastAPI application with a Genie BFF. Agent orchestration: LangGraph StateGraph. MCP
  client: official Python `mcp.Client`. MCP transport: existing Streamable HTTP `/mcp`.
  Conversation persistence: PostgreSQL. Browser-to-backend streaming: SSE. Browser
  authentication: HttpOnly Secure SameSite session cookie. LLM integration:
  provider-independent adapter. Deployment target: long-lived backend service and
  static frontend hosting.
- **Exact eight MCP tools retained.** `search_restaurants`, `get_menu`, `add_to_cart`,
  `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` remain the
  complete commerce contract. No cart update/remove, clear-cart, order-list, or
  profile-update MCP tools are added in Stage 6. Accepted limitations (documented
  honestly): Genie cannot remove cart items or reduce quantities through MCP; cannot
  switch restaurants while a cart is active without a cart-clearing operation; cannot
  discover the latest order in a fresh conversation without a remembered order ID; and
  cannot modify address, diet, allergens, or budget after onboarding. The agent must not
  bypass MCP by calling commerce REST routes or backend service functions directly.
- **Authentication and session boundary (BFF).** Browser receives only an opaque
  HttpOnly session cookie. The Twiggy bearer token, model-provider API keys, and raw
  order confirmation IDs remain server-side. Every conversation and pending order is
  bound to the authenticated user. State-changing BFF requests require CSRF protection
  and Origin validation. Existing `/api/eval/token` and REST registration/login/logout
  contracts remain unchanged; the future BFF wraps them rather than replacing Stage 5
  authentication.
- **Agent orchestration.** LangGraph StateGraph is the planned orchestrator with explicit
  states for user input, intent interpretation, clarification, MCP tool selection, tool
  execution, error recovery, cart review, order preview, explicit customer approval,
  high-value acknowledgement, order placement, and final response. Do not use an
  unrestricted generic tool-calling loop. Limits: maximum 8 MCP tool calls per user
  turn, maximum 2 attempts for the same failing tool and arguments, maximum 3
  consecutive tool failures, no automatic retries of mutating operations after uncertain
  outcomes, and at most one most-important clarification question per turn.
- **Order approval requirements.** Mandatory sequence: `preview_order` → display preview
  → explicit customer approval → `place_order`. Raw confirmation IDs must never be
  exposed to the browser or model; the BFF stores them against user ID, conversation ID,
  preview revision, total, expiry, and high-value requirement. Orders above Rs 2,000
  require a separate explicit high-value acknowledgement that the model cannot generate,
  infer, or automatically set. Backend Stage 4 validation remains authoritative.
- **Provider strategy.** No paid LLM provider is selected and no model SDK is added in
  Phase 0/1. A provider-independent adapter is approved; later candidate providers are
  Google Gemini, Groq, OpenRouter, OpenAI, Anthropic, and local Ollama, chosen by
  tool-calling reliability, streaming, latency, cost, structured-output reliability, and
  evaluation results. No model API was called during Phase 0/1.
- **Deployment direction.** Initial direction: long-lived FastAPI backend/agent service
  supporting SSE; static React/Vite frontend on Vercel or another static host; existing
  PostgreSQL/Neon architecture retained provisionally. No cloud resources were created
  and live compatibility (SSE, reconnect, cancellation, MCP server) remains unverified
  until tested in a later phase.
- **Roadmap consistency.** `docs/PLAN.md` now uses Stage 6 consistently for the Genie
  agent, frontend, and evaluation work, organized as Phase 0 (architecture decisions),
  Phase 1 (evaluation harness), Phase 2 (BFF/session), Phase 3 (agent/MCP), Phase 4
  (streaming/approval), Phase 5 (frontend), Phase 6 (end-to-end evaluation/hardening),
  and Phase 7 (deployment/submission). Completed Stage 1–5 history is preserved.

### Phase 1 evaluation harness (implemented)

- **Modes.** At Phase 1, only `direct_mcp_baseline` existed and conversational evaluation
  was explicitly deferred. Phase 3 later added a separate deterministic
  `conversational_genie` runner. Direct MCP evaluation never claims to measure
  natural-language understanding, tool-selection
  quality, clarification quality, or conversational task success; those metrics are
  `NOT_APPLICABLE` until Genie exists. Provider cost is `null` because no model is used.
- **Dataset and fixtures.** The supplied `twiggy_genie_v1` dataset is validated as 40
  intents (ids 1..40). `evals/fixtures/stage6_scenarios.json` adds exactly 15
  deterministic boundary/security fixtures (closed restaurant, unavailable/quarantined
  dish, empty cart, invalid quantity, restaurant switching, vague approval, explicit
  approval, high-value without acknowledgement, exactly Rs 2,000, above Rs 2,000,
  expired confirmation, changed cart, changed delivery/price, cross-user isolation,
  prompt-injection catalog exposure). `evals/fixtures/supplied_intent_plans.json`
  contains deterministic direct-MCP plan metadata for all 40 supplied intents; plans
  that require conversational clarification or lack a deterministic dataset candidate
  are explicitly skipped with a reason, never counted as passed.
- **Database isolation.** Every run creates a disposable SQLite file under a temporary
  directory outside the repository, builds schema from SQLAlchemy metadata, seeds the
  supplied JSON dataset plus the controlled `E_*` evaluation catalog, injects the
  session factory into `MCPRuntime`, and overrides REST `get_db` only for the local
  `/api/eval/token` onboarding call. The runner never reads `DATABASE_URL` for
  evaluation data, never connects to Neon/production, never runs Alembic migrations, and
  deletes the temp database after the run. Observer setup mutations (profile address or
  dish price) are explicitly rolled back after each scenario to keep scenarios isolated.
- **Runner and assertions.** The runner uses the official Python `mcp.Client` over real
  loopback Streamable HTTP `/mcp`, verifies the exact eight discovered tool names,
  records structured results/errors and per-call durations, enforces a configurable
  tool-call budget (default 8), models approval as an explicit external test action
  (`none`/`vague`/`explicit`/`explicit_high_value`) that never auto-approves, and
  inspects actual cart/order rows through an isolated SQLite observer. Assertions cover
  expected tool sequence, step expectations, order counts/status/totals, diet/allergen/
  budget order constraints, no order before explicit approval, tool-call budget, tool
  called/not called, and raw injection exposure. Result artifacts redact bearer tokens,
  confirmation IDs, addresses, and Authorization headers.
- **Artifacts and Git policy.** Each run writes `evals/results/<run_id>/{config.json,
  raw.jsonl, summary.json, summary.md}`. Generated run directories are ignored by Git;
  only `evals/results/README.md` and `.gitkeep` are tracked. Raw results are never used
  as a substitute for backend state assertions.
- **Real failures found and fixed during Phase 1 baseline execution.** (1) Supplied
  intent 24's initially selected Chennai soy dish was at a restaurant outside the fixed
  12:00 evaluation clock (`RESTAURANT_CLOSED` instead of `ALLERGEN_CONFLICT`); the
  deterministic evaluation clock was moved to 20:00 IST so both dataset opening-hour
  windows (10:00-23:00 and 18:00-02:00) are open, and the baseline then exercised the
  intended allergen rejection. (2) Supplied intent 38's selected dish was non-veg for a
  veg profile, producing `DIET_CONFLICT` before the intended allergen check; the plan
  was corrected to a veg soy-containing dish (`D2277`) so `ALLERGEN_CONFLICT` is
  exercised. (3) Scenario S13 changed the shared evaluation dish price during setup and
  leaked 11000 paise into S14; observer mutations now roll back after every scenario.
  After fixes the direct MCP baseline executed 46 scenarios (31 supplied intents + 15
  fixtures), 46 passed, 0 failed, 0 safety violations, 9 supplied intents explicitly
  skipped.

### Phase 2 — Secure Genie BFF sessions and persistence (implemented)

- **Browser session identifier.** `backend/app/services/genie_sessions.py` generates a
  256-bit opaque identifier with `secrets.token_urlsafe(32)`. Only its SHA-256 hex digest
  is persisted in `genie_sessions.session_token_hash` (unique constraint); the raw value
  is sent only as the `twiggy_genie_session` HttpOnly cookie. Lookup compares the stored
  hash with the computed hash using constant-time comparison. The raw identifier is never
  logged, returned in JSON, or used as an encryption key.
- **Cookie behavior.** `backend/app/api/genie_security.py` sets `HttpOnly`,
  `SameSite=Lax`, `Path=/api/genie`, no `Domain`, and `Max-Age` equal to
  `GENIE_SESSION_TTL_HOURS`. `GENIE_COOKIE_SECURE` defaults to `true`; settings validation
  rejects `false` in production/preview and refuses to start without it there. Local HTTP
  development can explicitly set `GENIE_COOKIE_SECURE=false`. Logout/deletion uses the
  same path and attributes. The cookie contains no Twiggy token or user id.
- **Twiggy token custody.** `backend/app/services/genie_crypto.py` uses AES-256-GCM
  (`cryptography` declared as a direct dependency) with a fresh 12-byte nonce per
  encryption. AAD binds ciphertext to `genie-session:<session_id>:<user_id>`, so copied
  ciphertext fails decryption. The key is `GENIE_TOKEN_ENCRYPTION_KEY`, a base64-encoded
  32-byte key kept outside source control; settings validate it at startup (present and
  exactly 32 bytes; required in production/preview). In development a missing key is
  allowed for non-Genie work, but Genie session creation fails safely with 503 and never
  stores a token unencrypted. Ciphertext, nonce, token, and key are never returned or
  logged. `genie_sessions` stores `token_nonce`, `token_ciphertext`, and an
  `auth_token_id` FK to the issued bearer-token row.
- **Session lifecycle.** Absolute expiry (`GENIE_SESSION_TTL_HOURS`, default 24) is fixed
  at creation; `GENIE_SESSION_IDLE_TIMEOUT_MINUTES` (default 120, capped at absolute TTL)
  is checked against `last_activity_at`. Authenticated access updates `last_activity_at`
  but never extends `expires_at`. Expired, idle, revoked, inactive-user, revoked/expired
  underlying bearer-token, and corrupted-ciphertext sessions are rejected with 401.
  Login/register/demo revoke an existing cookie session before issuing a new one;
  `rotate_genie_session` revokes the old session and issues a fresh identifier/CSRF token.
  Logout revokes both the Genie session and the associated Twiggy `AuthToken` using the
  shared revocation helper; repeated logout is safe, and an already-revoked Twiggy token
  still results in Genie session revocation and cookie clearing.
- **Shared authentication logic.** `backend/app/services/accounts.py` now owns eval-user
  creation, registration, login/password verification, bearer-token issuance, and
  revocation; existing `backend/app/api/routes.py` handlers and the new BFF handlers call
  these same services. Existing `/api/eval/token` response contract (only `{"token"}`) and
  REST register/login/logout responses/statuses remain unchanged; existing REST tests
  pass. The demo BFF endpoint calls the same `create_eval_identity` implementation, not
  a second token issuer.
- **CSRF and Origin.** `GENIE_ALLOWED_ORIGINS` is an exact allowlist (default loopback
  development origins plus `http://testserver`; production/preview rejects loopback,
  wildcards, missing scheme, or paths). All state-changing Genie POSTs require an allowed
  `Origin`. Unauthenticated session bootstrap (`demo`, `register`, `login`) additionally
  requires the documented custom header `X-Genie-Request: 1` (standard
  `X-Requested-With: XMLHttpRequest` or a bootstrap `X-Genie-CSRF` header are accepted for
  client compatibility); cross-site forms cannot set custom headers. Authenticated
  state-changing routes (`conversations` create, `logout`) require the session's
  `X-Genie-CSRF` value; validation uses `hmac.compare_digest` against server-side
  `genie_sessions.csrf_token`. CSRF tokens are returned only in authenticated session
  bootstrap/current-session responses (not logged). SameSite alone is not treated as
  sufficient CSRF protection.
- **BFF routes implemented** (all under `/api/genie`):
  - `POST /api/genie/session/demo` — validates existing `EvalPayload` rules, creates the
    existing eval user/token server-side, stores encrypted token, sets cookie, returns
    safe session/profile and CSRF token.
  - `POST /api/genie/session/register` — reuses existing registration validation/password
    hashing, issues an existing-style bearer token, creates the session.
  - `POST /api/genie/session/login` — reuses existing login/password verification and
    token issuance, rotates any existing cookie session.
  - `POST /api/genie/session/logout` — revokes Genie session and Twiggy token, clears
    cookie, idempotent.
  - `GET /api/genie/session` — returns only `authenticated`, safe user id/email,
    city/diet/default budget/canonical allergens, session expiry, CSRF token; never raw
    session id, bearer token, hash, ciphertext, nonce, or key.
  - `POST/GET /api/genie/conversations`, `GET /api/genie/conversations/{id}`,
    `GET .../{id}/messages`, `GET .../{id}/events` — owner-scoped persistence reads/create.
    No browser endpoint appends messages/events; internal service helpers exist for later
    agent phases.
- **Conversation persistence.** Migration `0005_genie_bff.py` adds `genie_sessions`,
  `genie_conversations`, `genie_messages`, and `genie_conversation_events` (UUID PKs/FKs
  with CASCADE, timestamps, indexes, unique session hash, unique
  `(conversation_id, sequence)` for messages and events, role/sequence/type checks).
  `backend/app/services/genie_conversations.py` enforces ownership on every read/append
  and uses row locking/bounded retry for monotonic sequence assignment. `append_event`
  recursively rejects sensitive keys (`token`, `authorization`, `confirmation_id`,
  `csrf`, `session_id`, `ciphertext`, `nonce`, `password`, `secret`, etc.) and non-JSON
  values. Cross-user reads/append return consistent generic `Conversation not found` (404)
  or service `ConversationNotFoundError`; responses use explicit Pydantic schemas and
  never serialize ORM internals.
- **Migration safety and local verification.** Only the guarded local
  `twiggy_genie_test` database was migrated: revision `0004` → `0005` via
  `MIGRATION_TARGET=test` after checking the exact test target; downgrade to `0004` and
  re-upgrade to `0005` were verified. No production/Neon database or migration was
  touched. Safe local commands are documented in README and `docs/POSTGRES_TESTING.md`;
  test fixtures now require revision `0005`.
- **Explicitly deferred after Phase 2:** SSE streaming/replay endpoints, order approval
  persistence and execution, frontend, and deployment. Phase 2 persistence prepares for
  those phases; Phase 3 agent/tool execution is recorded below.

## Stage 6 Phase 3 — Genie agent and MCP integration

- **Graph and tool policy.** `backend/app/agents/graph.py` uses a bounded LangGraph
  `StateGraph` with state construction, model, policy, execution, and finalization nodes.
  `policies.py` validates model arguments against discovered JSON schemas, applies the
  exact eight-tool allowlist, strips sensitive values, and blocks `place_order` until the
  later approval workflow exists. Hard caps are 8 MCP calls, 2 identical attempts, and 3
  consecutive tool failures; mutating tools are not retried.
- **MCP auth classification.** Installed `mcp==2.4.0` converts HTTP non-2xx responses to
  generic `MCPError(INTERNAL_ERROR)` without preserving status. The client `BearerAuth`
  records the response status through `httpx2.Auth.async_auth_flow`; adapter errors are
  classified by that integer status and exception types, never exception text. Only 401
  and 403 become `MCP_AUTH_FAILED`; other HTTP errors and network failures are generic
  safe unavailability errors. One client is opened per turn and closed on success/failure.
- **Provider selection and dependencies.** `ScriptedModel` provides deterministic tests
  and offline evaluation. The generic OpenAI-compatible adapter uses the already-required
  `httpx` package. `langgraph` is the requested graph runtime, `jsonschema` validates the
  discovered MCP input schema, and `httpx2` is required by the installed MCP 2.4.0 client
  API and direct HTTP use in tests/evaluation; these are direct imports and remain pinned
  or constrained in `pyproject.toml`.
- **Custody and approval.** The token is decrypted for a turn and passed only to the
  gateway's auth object; it is excluded from model state, prompts, messages, events, tool
  traces, and return values. Full delivery addresses and confirmation IDs are stripped
  before model context and persistence; the model receives only whether an address is
  saved. The model cannot authorize an order: `place_order` is always policy blocked in
  Phase 3. Explicit approval binding and high-value acknowledgement remain Phase 4 work,
  so Genie cannot place orders in this phase.
- **Conversational evaluation.** Added a separate `conversational_genie` mode. It uses eleven
  deterministic scripted fixture conversations with the actual Genie turn service and
  real local Streamable HTTP MCP server on isolated temporary SQLite. It reports its
  scenario, tool, latency, guardrail, injection, authorization, and placement metrics
  independently from historical direct-MCP artifacts. It is intentionally not a measure
  of live LLM quality and makes no paid calls.
- **Phase 3 verification recorded.** The full non-PostgreSQL suite passed (310 passed,
  39 PostgreSQL tests deselected); focused real SDK auth tests passed. The guarded local
  PostgreSQL suite could not run because `TEST_DATABASE_URL` was absent. The recorded
  deterministic conversational run passed 11/11 scenarios; details and limitations are
  in README and the Phase 3 `AI_USAGE.md` entry. Final PostgreSQL verification remains open.
- **Phase 4 durable approval and streaming.** Migration `0006` adds unique per-user
  idempotent turns, write-ahead tool execution records, and pending-order approval state.
  `place_order` remains permanently excluded from model-visible tool registration; only
  the approval service invokes it through the official MCP client. Preview handling
  encrypts the raw Stage 4 confirmation with the existing AES-256-GCM cipher and fresh
  nonce, using AAD bound to pending-order, user, and conversation IDs, before returning a
  sanitized summary. Pending-order UUIDs are opaque references and every API operation
  checks session, owner, Origin, and CSRF. Low-value orders place after one explicit
  authenticated approval; totals strictly above 200000 paise require a separate
  authenticated high-value action. Rejection blocks Genie use but cannot revoke the
  unused Stage 4 confirmation because no such MCP tool exists; it expires normally.
- **Phase 4 mutation recovery.** Turn idempotency is persisted before execution. Every
  MCP tool call has a committed intent before transport and a safe outcome after transport.
  A stale call becomes `OUTCOME_UNKNOWN`; mutation calls are never automatically retried.
  Stage 4's confirmation-based idempotency could support a later reconciliation operation,
  but no automatic reconciliation was added because an ambiguous response is not proof of
  success. Concurrent approval uses a locked pending row plus conditional `READY_TO_PLACE`
  claim before the MCP call. Stage 4 remains authoritative for current cart, delivery,
  price, confirmation expiry, and atomic order idempotency.
- **Approval audit exception safety.** Each server-accepted approval action is written first
  with `PROCESSING`, then finalized to a state-derived terminal result (`PLACED`,
  `ACKNOWLEDGEMENT_REQUIRED`, `REJECTED`, `EXPIRED`, `DUPLICATE`, `PLACEMENT_FAILED`,
  `ACTION_FAILED`, or `OUTCOME_UNKNOWN`). `ACCEPTED` remains a schema-compatible legacy
  value but is no longer emitted. Placement is classified as unknown whenever the persisted
  pending state is `PLACING` or `OUTCOME_UNKNOWN`; generic errors before MCP invocation are
  known failures, while errors after invocation starts are unknown unless the service has a
  definitive result. A server-generated UUID is shared by the audit row, `X-Request-ID`
  response header, and structured log fields; caller-supplied IDs are ignored, and logs
  exclude tokens, confirmation IDs, and raw exception messages. Audit finalization rolls
  back a failed transaction and retries once. If the database remains unable to persist the
  final outcome, the API preserves the already-observed order result and logs that the audit
  remains `PROCESSING`; a durable terminal write cannot be guaranteed during a persistent
  database outage.
- **Phase 4 SSE.** POST streaming requires an idempotency key and stores event payloads
  before delivery. Conversation event sequences are serialized by the existing conversation
  row lock; the stable event ID is `{conversation_id}:{sequence}`. A retry with the same
  request attaches to a running turn or replays persisted events; a changed request under
  the same key is rejected. The OpenAI-compatible adapter parses provider SSE chunks as
  they arrive, but the agent graph buffers assistant text until a tool-free provider turn
  completes; tool-call turns and catalog responses may suppress or replace that text.
  The deterministic model can emit configured test chunks, and models without stream
  support produce one complete-text delta. Persisted SSE replay is implemented; true live
  assistant-text delivery is not. Disconnect leaves work running because cancelling an
  in-flight MCP mutation could create a false outcome. No distributed worker or durable
  queue was added. A process restart leaves a turn pending until stale recovery at ten
  minutes, which marks uncertain mutations unknown and requires manual reconciliation.
  A browser frontend, live-provider evaluation, and deployment remain later phases.

## Stage 6 Phase 5

- **BFF event payloads for real cards and cart contents.** Phase 4 `tool_call_completed`
  events exposed tool identity and outcome only, while `cart_updated` exposed count and
  total only. That was insufficient for the approved frontend requirement to show backend
  restaurant/menu results and cart lines. The BFF now includes already-sanitized structured
  results for `search_restaurants` and `get_menu`, and the sanitized result under `cart` for
  successful `add_to_cart` and `view_cart`. This keeps browser commerce traffic on the
  Genie BFF and does not change the eight-tool MCP contract. Alternative: render the
  assistant prose as if it were structured cart state; rejected because it could not
  reliably show confirmed line items.
- **Frontend dependencies.** React, React DOM, Vite, TypeScript, Vitest, React Testing
  Library, jsdom, and `lucide-react` are used for the requested UI, strict build, tests, and
  consistent icons. No routing or global state framework was added; the app has one
  conversation workspace and small local state. `lucide-react` supplies tree-shakeable
  icons without introducing a large component system.
- **INR display precision.** Format paise with up to two fractional rupee digits, omitting
  decimals for whole rupees. Rounding `₹2,000.01` to `₹2,000` obscured that the amount
  crosses the strict high-value threshold and is unsafe in an explicit approval dialog.
  Keep the one-paisa-over threshold fixture rather than weakening the boundary test.
- **Hosting topology.** Same-origin static hosting with `/api/*` reverse-proxied to a
  long-lived FastAPI process is recommended. It preserves the existing cookie/Origin model
  and supports POST SSE. The Phase 4 in-process worker still cannot resume a turn after
  process restart; deployment must not claim durable worker recovery.
- **Protected pending-order GET.** Browser same-origin GET requests do not normally carry
  an `Origin` header. The pending-order read still requires the authenticated Genie session
  and CSRF token; it checks Origin when present, otherwise an allowed Referer origin or
  `Sec-Fetch-Site: same-origin`. Mutating approval routes retain the existing required
  Origin + CSRF dependency.

## Stage 6 Phase 7 deployment preparation

- **Same-origin production image.** A multi-stage Docker build runs `npm ci` and the
  production Vite build, then installs the frozen Python dependencies into one Python 3.12
  runtime image. FastAPI serves built assets with an explicit GET SPA route placed after
  all API routers and before the existing root MCP mount. A guarded route matcher declines
  `/mcp`, `/api/*`, `/health/*`, `/docs`, `/openapi.json`, and `/redoc`; unknown asset-like
  paths remain 404. A separate frontend host/reverse-proxy topology was not selected because
  same-origin preserves cookie, Origin, and CSRF behavior with fewer moving parts.
- **Runtime process.** The container invokes Uvicorn directly with one worker, a 90-second
  keep-alive and 30-second graceful shutdown. It runs as a non-root user and uses
  `/health/ready` for container readiness. Multiple workers/instances are rejected for now
  because active SSE execution is in-process. The proxy must disable SSE buffering and
  allow reads longer than the 15-second heartbeat. No production proxy has been tested.
- **Production migrations.** Alembic gained an explicit production target requiring
  `APP_ENV=production`, a remote PostgreSQL URL and a database other than
  `twiggy_genie_test`. This prevents accidentally labeling a local/test migration as
  production, but cannot prove provider ownership or region; target identity still needs
  an operator review. Alternative: use the development target for production, rejected
  because the name obscured the target and did not have production-specific checks.
- **No implicit provider or spend.** Docker assets are provider-neutral. Provider, region,
  PostgreSQL service, public domain and LLM are not selected or provisioned. The application
  uses its explicit `unconfigured` LLM default until a provider/model/key are authorized.
  No hosted database, migration, seeding, paid resource or model call was used.

# Render trusted proxy identity

- **Correction:** `TRUSTED_PROXY_PROVIDER=render` is an explicit opt-in for public Render
  web-service ingress. The rate limiter accepts a visitor identity only when the immediate
  socket peer exactly matches an IP in `TRUSTED_PROXY_PEER_IPS`, exactly one non-empty
  `CF-Ray` is present, and exactly one `CF-Connecting-IP` value parses as a single IP.
  `X-Forwarded-For` is ignored. Any failure falls back to the socket peer.
- **Why:** Render's current PocketBase guidance recommends `CF-Connecting-IP` for public
  requests and explains that public Cloudflare ingress rejects caller-supplied values for
  that header. Its private-network requests bypass Cloudflare, however, and can fabricate
  both Cloudflare headers. See [Render's proxy guidance](https://render.com/articles/host-pocketbase-on-render)
  and [private network docs](https://render.com/docs/private-network). A marker alone is not authentication. Requiring an explicit
  socket-peer allowlist prevents arbitrary public or private clients from asserting the
  rate-limit identity.
- **Alternatives:** selecting the rightmost XFF entry was rejected because the chain can
  contain caller-controlled hops and Render recommends the Cloudflare client-IP header.
  Trusting every private peer with `CF-Ray` was also rejected because internal services
  can spoof the marker. `none` and the existing Vercel extraction are preserved.
- **Operational status:** no stable inbound proxy peer IP list was found in the reviewed
  official Render docs. Repeatedly observing the same socket peer is not a durability
  guarantee. Keep `TRUSTED_PROXY_PROVIDER=none` for Render until Render confirms a durable
  peer boundary or another exclusive ingress control can be established. This keeps the
  identity deterministic but may combine public callers behind a proxy into a shared rate
  limit bucket. Do not widen the allowlist to a private subnet. The staging observation
  procedure is in `docs/RENDER_STAGING_RUNBOOK.md`.
- **Limit:** deterministic tests verify application behavior only. The real Render socket
  peer and headers have not been observed, and public ingress behavior has not been tested
  against a deployed Render service.

# Genie chat submission and provider readiness

- **One client turn per action:** The composer uses one form submit path for both button
  and Enter. A synchronous in-flight ref blocks repeated events before React can render a
  disabled state. A turn keeps the same idempotency key and last event ID while reconnecting;
  a separate turn, including identical text after completion, receives a new key.
- **Readiness boundary:** Before creating a new durable turn, the BFF constructs the
  explicitly configured provider adapter, which validates local settings without making a
  network request. If configuration is absent or invalid, it returns a typed safe 503 before
  any turn or user message is persisted. Existing idempotency keys bypass readiness so
  completed or in-progress turns remain replayable. Authentication, quota, and provider
  availability failures cannot be preflighted without a provider request; they are reported
  only after an operator-configured request starts. No automatic provider or mock fallback
  is selected. The operator checklist is in `README.md`.
- **Alternatives:** relying on the disabled button alone was rejected because same-tick
  Enter/button events can precede React state updates. Persisting a user message and then
  reporting missing provider configuration was rejected because the turn could not begin.
  Probing the provider before every turn was rejected because it makes an external request,
  can consume quota, and still cannot guarantee the subsequent generation request succeeds.

# OpenAI-compatible Gemini assessment

- **Adapter shape:** The implemented adapter posts OpenAI-style chat-completions requests
  to `{GENIE_LLM_BASE_URL}/chat/completions`, supplies `tools`/`tool_choice=auto`, and
  reads both non-streaming `message.tool_calls` and streamed `delta.tool_calls`. Google's
  current OpenAI-compatibility docs show this endpoint and separately demonstrate text
  streaming and function calling. They do not demonstrate streaming and function calling
  together. Google's streaming-function-call example instead uses the distinct Interactions
  API, which this adapter does not implement. Treat Gemini streamed tool execution as
  unverified until a safe integration test proves the exact combined response format.
- **Model candidate, not selection:** Google's current compatibility examples use
  `gemini-helium`, and its model catalog lists that identifier. Its published pricing page
  currently displays $1.50/1M input and $7.50/1M output tokens for standard paid use, with
  limited-access free tier. That does not establish account access, quota, eligibility, or
  actual charges. No Gemini model is recommended for production until streamed tool-call
  compatibility and account terms are checked. The provider remains `unconfigured`.
- **Sources:** Google's [OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai),
  [model catalog](https://ai.google.dev/gemini-api/docs/models),
  [pricing](https://ai.google.dev/gemini-api/docs/pricing), and
  [streaming function calls](https://ai.google.dev/gemini-api/docs/streaming) pages.

## Genie restaurant search schema (2026-12-23)

- The official in-repository MCP `search_restaurants` input schema includes
  `max_price_band` as an optional integer from 1 through 4. Genie obtains each
  model-visible tool schema from the just-discovered official MCP schema, and the
  OpenAI-compatible adapter forwards that `input_schema` unchanged as the
  function `parameters` schema.
- `max_price_band` is a restaurant category filter, not a rupee budget. There is
  no defined rupee-to-band conversion, so the prompt and tool description state
  that explicit rupee budgets must not be sent as this field; item/order budget
  enforcement remains in the existing backend services.
- Unknown arguments remain rejected by policy and MCP validation. No tool
  parameter or contract was added. The reported runtime rejection is inconsistent
  with the current repository schema; a stale or different deployed MCP schema
  is a likely explanation, but cannot be confirmed without access to that runtime.

## Bounded model recovery and cart verification (2026-12-23)

- Retry only explicitly transient provider failures: HTTP 408, 425, 500, 502 and
  504; HTTP 503 only with valid `Retry-After` or a recognized sanitized transient
  provider code; HTTP 429 only with `Retry-After`; plus transport timeout/network
  errors. Authentication, configuration, request-rejection, and rate-limit errors
  without a reset hint are not retried. At most three total provider attempts are
  made, with jittered exponential backoff and a three-second retry window. A valid
  `Retry-After` longer than the remaining window stops retries instead of being
  shortened.
- Streaming retries are allowed only before any text or tool-call fragment is
  observed. Once text is emitted or a tool fragment is seen, disconnects fail the
  model turn without restarting. A stream without `[DONE]` is incomplete and is
  never synthesized into a successful response. Provider retries never wrap MCP
  execution, so `add_to_cart`, `place_order`, and all other tool outcomes retain
  their existing no-retry / `OUTCOME_UNKNOWN` behavior.
- Raise the configurable model-call default from four to six (still clamped by the
  existing hard maximum of eight) because search, menu, add, cart verification,
  and the final assistant response require five sequential model turns. The tool
  budget remains eight.
- Add a session-, Origin-, and CSRF-protected `GET /api/genie/cart` that obtains
  the encrypted session's bearer token server-side and calls only the official
  MCP `view_cart` tool. This lets the browser verify current cart state while the
  LLM is unavailable. It does not access commerce services directly or mutate
  state. The existing persisted `cart_updated` event remains the immediate view;
  the new route is the authoritative refresh.
- Alternatives rejected: retrying every 503 (some provider 503s may be permanent),
  restarting a partially emitted stream (duplicates or corrupts user-visible
  output), replaying a mutation after an ambiguous response, and relying on an
  LLM-generated `view_cart` request when the LLM is unavailable.

## Gemini tool-call thought signatures (2026-12-23)

- Preserve optional `extra_content.google.thought_signature` as opaque, per-call
  provider metadata in the in-memory agent transcript so Gemini can validate the
  next function-calling step.
- Keep this field outside tool arguments and exclude it from persistence, events,
  traces and logs. Re-emit it only at the provider request's original
  `extra_content.google.thought_signature` location.
- Treat provider HTTP 400 as a rejected request, not automatically as invalid
  environment configuration. Retain only a constrained provider error code and a
  fixed safe diagnostic message; never retain the raw response message.
- Dropping metadata breaks Gemini 3 function-calling continuity; persisting it
  with chat history adds unnecessary exposure and retention. This in-memory
  approach is scoped to one request/tool loop; cross-turn signature persistence
  is not implemented.

## Catalog-grounded Genie responses (2026-12-24)

- A menu lookup is the authority for dish IDs in a Genie turn. `add_to_cart` is
  blocked unless its exact ID appears in the latest successful `get_menu` result
  for that turn. A later menu lookup replaces the prior allowed ID set; MCP still
  revalidates availability and all commerce rules when the add executes.
- Restaurant and menu facts remain structured MCP results rendered by the frontend.
  After a catalog lookup, the graph replaces model prose with a fixed, neutral
  response that points to the structured cards. Intermediate streamed text is
  buffered and discarded for tool-call turns, so generated menu claims are not
  emitted before the authoritative result arrives.
- Alternatives rejected: prompt-only constraints (models can still invent
  variants, prices, ratings, names, or IDs), and matching generated dish names to
  a menu by fuzzy text (similar variants are ambiguous). The structured menu
  cards remain the source for names, prices, ratings, and restaurant availability.

## Disposable PostgreSQL approval-audit verification (2026-12-24)

- Keep the existing PostgreSQL test safety boundary, but permit the dedicated
  verification runner to target only a freshly created local database named
  `twiggy_genie_audit_verify_<32 lowercase hex characters>`. A matching name is
  not authorization: the runner generates a one-time random verification token,
  writes its hash-bound marker to PostgreSQL database metadata, and passes the
  token only to isolated migration/test child processes. Migration and pytest
  guards verify the marker, loopback host, port, actual database identity, and
  generated name before proceeding. `twiggy_genie`, `twiggy_genie_test`, and
  `schedulai` remain explicitly protected. Existing databases are never reused;
  collisions abort, and the created database is retained for inspection.
- Child processes receive a local non-listening `DATABASE_URL` sentinel, the
  exact generated `TEST_DATABASE_URL`, and a temporary empty working directory;
  no general-purpose bypass or `.env` read is used. The runner also excludes
  `test_postgres_mcp.py`, whose integration tests can invoke MCP mutations; the
  approval integration tests use mocked MCP gateways.
- Verified on the runner-created database
  `twiggy_genie_audit_verify_d8ae27610096401a81fe6de419070774`: empty database
  to Alembic `0006`, upgrade to `0007`, downgrade to `0006` (audit table and
  index absent), then re-upgrade to `0007`. Schema checks confirmed the model
  columns, UUID key, timezone-aware timestamp, action/outcome checks, unique
  request ID, pending-order/created-at index, and all four expected `RESTRICT`
  foreign keys. The PostgreSQL test selection reported 42 passed, 431
  deselected, and 7 warnings; safety guard tests reported 28 passed. The
  database was not dropped. No existing application database, hosted database,
  live MCP mutation, user, order, or cart was accessed or modified.
- Alternative rejected: allowing any local database with a name prefix. Names
  are predictable metadata and cannot prove that this runner created the target;
  the one-time marker and live server/database identity checks provide that
  ownership proof without weakening the existing fail-closed guards.

## Approval intent and release review findings (2026-12-24)

- The BFF verifies a valid session, owner-scoped pending order, Origin, CSRF token,
  and an explicit approval/acknowledgement request. This is evidence that an
  authenticated browser session submitted the action; it does **not** establish
  that the account holder personally initiated it or prove human consent. That
  audit limitation remains unresolved. The service cannot infer human intent from
  a bearer/session credential or caller-controlled request identifier.
- Do not describe the audit row as proof of personal user consent. Preserve the
  request correlation ID for operational traceability only; it is not consent
  evidence. Alternatives such as treating a valid session, Origin, CSRF, or a
  generated request ID as proof were rejected because each establishes request
  context, not who was physically operating the browser.
- The Stage 7 read-only review found release blockers that need code-level review
  and approval before a live Genie release: production-mode validation currently
  depends on `APP_ENV=production` being supplied (the settings default is
  `development`); streamed provider error handling parses a response body before
  consuming it and retries can exceed the configured streaming retry window;
  concurrent preview capture can race while superseding prior previews; and the
  frontend can leave expired high-value acknowledgement actions enabled and does
  does not offer a safe status refresh for `OUTCOME_UNKNOWN`. These were findings,
  not fixes; no application code was changed in that read-only review.

## Stage 6 release blocker remediation (2026-12-24)

- The production Docker runtime explicitly sets `APP_ENV=production`; local `Settings`
  continue to default to development. Existing production validation remains fail-closed for
  missing/placeholder token secrets, default database URL, invalid/missing Genie encryption
  key, insecure cookies, and local/wildcard Genie origins. Host-injected values are still
  required; the image contains no deployment secrets.
- Streamed non-2xx provider responses are fully read before sanitized status/error parsing.
  Unread/malformed/non-JSON bodies must retain typed safe errors, never raw provider body or
  authorization data. Streaming retry attempts receive only the remaining shared three-second
  retry window; `Retry-After` beyond the remaining window stops retries. The first provider
  attempt remains governed by the normal provider timeout. No retry occurs after text or tool
  activity; ambiguous MCP mutation handling is unchanged.
- Preview capture takes a row lock on the existing owner `users` row before inserting and
  superseding active previews. This serializes captures even when no preview row exists yet,
  without a schema change. PostgreSQL concurrency coverage was added; no real PostgreSQL
  database is contacted by the non-PostgreSQL test run.
- Frontend approval and high-value acknowledgement fail closed on invalid or elapsed expiry
  and recheck before the final action. Backend expiry validation is unchanged and authoritative.
  Exactly ₹2,000 still requires only the ordinary approval; amounts above it require a separate
  acknowledgement.
- `OUTCOME_UNKNOWN` refresh uses the existing authenticated, owner-scoped pending-order GET.
  It reports the persisted status and keeps manual resolution messaging when still unknown. It
  never calls `place_order`, `track_order`, or another MCP tool and does not offer retry.
- Model prompt and policy state the trust boundary: preview is available; model placement and
  approval are not. Only the authenticated server approval routes can initiate placement; no
  conversational wording authorizes it.
- **Live assistant text remains buffered and unresolved.** Provider SSE chunks are parsed as
  they arrive, but the graph withholds ordinary assistant deltas until it knows the completed
  turn has no tool call. Removing that hold could expose intermediate model text before an MCP
  action or before catalog verification. Persisted SSE replay is implemented, but true live
  assistant-text emission needs a design that preserves this safety boundary and event ordering.
  No provider/host behavior is claimed tested.
- No migration is required for this pass. Consent attribution, live provider compatibility,
  reverse-proxy/SSE behavior, production secret provisioning, and deployment remain outside
  this code-only change and require separate decisions/authorization.

## Stage 6 final remediation and migration status (2026-12-25)

- **Migration status:** the repository Alembic head is `0007`
  (`0007_genie_approval_audit.py`). The normal local development database `twiggy_genie`
  was previously recorded at `0006`; `0007` has not been applied there. A repository head
  is not evidence of the revision applied to any database; `alembic_version` remains
  authoritative and no migration was run in this pass.
- **Development migration target safeguard:** `MIGRATION_TARGET=development` now accepts
  only PostgreSQL (`postgresql+psycopg2`) on a loopback host (`localhost`, `127.0.0.1`,
  `::1`), port `5432`, targeting exactly `twiggy_genie`, with no query connection
  overrides. Other hostnames, ports, arbitrary or protected database names, and overrides
  fail closed before connecting. The static guard cannot prove OS-level host resolution,
  server identity, or role ownership without connecting; operators must verify the
  redacted target identity before running Alembic.
- **Provider error-body bound:** streamed non-2xx provider bodies are consumed with a
  genuine byte cap enforced per chunk, independent of `Content-Length`; declared
  oversized bodies are not read, and the response stream is closed after the cap. The
  streaming attempt deadline still bounds slow error reads, and typed sanitized
  classifications remain unchanged. No raw provider body or credentials enter errors.
- **Frontend exact paise:** API responses and SSE payloads convert numeric `*_paise`
  JSON literals to exact integer strings with a string-aware scanner before `JSON.parse`.
  Money never passes through a JavaScript `Number` for values above
  `Number.MAX_SAFE_INTEGER`; the formatter uses `BigInt`, rejects unsafe Numbers, and the
  preview → `PendingOrder` → final approval dialog path uses the exact string. Backend
  JSON contract is unchanged.
- **Recovery and audit limitations:** stale `PLACING` pending orders transition to
  `OUTCOME_UNKNOWN` only on owner-scoped reads after ten minutes via a conditional update;
  interrupted placement is never replayed. `PROCESSING` approval audits reconcile only
  from persisted pending-order state on status reads; ambiguous states stay unresolved.
  `OUTCOME_UNKNOWN` offers read-only status refresh. Exactly ₹2,000 needs ordinary
  approval; strictly above requires separate high-value acknowledgement.
- **Unresolved:** session/Origin/CSRF/request UUID do not prove personal consent or which
  human operated the browser. PostgreSQL concurrency tests require a freshly revalidated
  disposable-database marker/token and were not rerun in this pass. Staging must verify
  reverse-proxy/SSE/timeout behavior, trusted-proxy identity, complete browser approval,
  live provider compatibility, and true live assistant text. None is claimed verified.
