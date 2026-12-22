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
