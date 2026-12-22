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
