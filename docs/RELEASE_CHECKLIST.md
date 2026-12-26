# Stage 6 closeout and Stage 7 release checklist

This is a release-preparation record, **not deployment authorization**. No hosted resource,
provider, migration, seed, or deployment may be used until separately approved. The
code-level review findings below have regression fixes in the working tree; the remaining
release prerequisites and unverified environment behaviors are listed explicitly and are
not waived by passing tests.

## Current evidence

### Stage 6 verification

- Disposable PostgreSQL verification previously completed on
  `twiggy_genie_audit_verify_d8ae27610096401a81fe6de419070774`: empty → `0006` → `0007` →
  downgrade to `0006` → re-upgrade to `0007`; audit schema, checks, unique request ID, index,
  and four `RESTRICT` foreign keys were verified. PostgreSQL selection: 42 passed, 431
  deselected, 7 warnings. Database safety tests: 28 passed.
- This closeout confirmed that disposable database is still local at revision `0007`, and its
  marker comment prefix is present. The original one-time verification token was intentionally
  not retained, so the complete marker hash cannot be revalidated; PostgreSQL tests were not
  rerun.
- The explicitly targeted local development database `twiggy_genie` is at revision `0006`.
  `users`, `genie_pending_orders`, `genie_conversations`, and `genie_turns` exist;
  `genie_approval_audit` is absent. Migration `0007` has **not** been applied there.
  Repository Alembic head is `0007`; the repository head is not evidence of the revision
  applied to any database. `MIGRATION_TARGET=development` now statically restricts the
  target to loopback PostgreSQL port 5432, database `twiggy_genie`, with no query
  overrides; it cannot prove OS host resolution, server identity, or role ownership
  without connecting, so verify the redacted target before running Alembic.
- Current isolated non-PostgreSQL selection: 413 passed, 45 deselected, 62 warnings. It ran
  from `backend/tests` with a non-connectable `DATABASE_URL` sentinel and excluded
  `test_mcp.py`, `test_evaluation_integration.py`, PostgreSQL-marked tests, and
  `test_official_mcp_preview_capture_and_approved_placement`; no live MCP mutation was invoked.
  Focused approval/provider/config selection: 193 passed, 2 deselected, 62 warnings.
- Frontend: 49 passed. TypeScript check and production frontend build passed. Ruff check,
  Ruff format check (121 files), `uv lock --check`, and final `git diff --check` passed.
  No dependencies changed. PostgreSQL tests were not run because this pass did not revalidate
  the retained database marker/token and database access was prohibited.
- Historical Stage 6 functional and safety eval evidence remains in `docs/AI_USAGE.md` and
  `evals/results/`; no live Gemini run has been performed.

### 2026-12-25 final remediation verification (no database or live provider)

- Repository Alembic head is `0007`; the normal local development database
  `twiggy_genie` was last recorded at `0006` and was not migrated. No database was
  contacted in this pass.
- Backend safe non-PostgreSQL selection from an isolated `/tmp` working directory with a
  non-connectable `DATABASE_URL` sentinel, `TEST_DATABASE_URL` unset, no `.env`, and
  `-m "not postgres"`: **458 passed, 46 deselected, 64 warnings**. Excluded real-MCP
  mutation/evaluation modules: `test_mcp.py`, `test_evaluation_integration.py`, and
  `test_official_mcp_preview_capture_and_approved_placement`; PostgreSQL tests were not
  run.
- Focused backend groups: provider error-body/migration-target tests **52 passed**;
  agent/provider/audit/stale/config regression selection **115 passed**; MCP client/schema
  and evaluation unit tests **26 passed**; Genie BFF session/persistence **26 passed**;
  named prompt-injection/security tests **7 passed**.
- Frontend: **64 passed** across 5 test files; `npm run typecheck` passed; `npm run build`
  passed. `tsc -b` is part of the production build and type-checks the app.
- Ruff check passed; Ruff format check passed (**129 files**); `uv lock --check` passed
  (80 packages resolved); `git diff --check` passed. Secret-pattern review of the diff and
  untracked files found no credentials.
- No migration, database connection, MCP mutation/order action, deployment, commit, push,
  or `.env` read occurred. PostgreSQL concurrency/approval-audit tests remain unexecuted.

### Local pre-migration backup

A custom-format backup of local `twiggy_genie` was created only after verifying the actual
connection identity (`twiggy_genie`, `127.0.0.1`, port `5432`, role `krishgupta`). The archive
is outside the repository at `~/TwiggyCore-backups/`:

- `twiggy_genie_20261224_pre0007_786d1dfb84f44c34a1869ae2e352a0e9.dump`
- Size: 158,239 bytes; permissions: `0600` (`-rw-------`)
- `pg_restore --list` completed successfully.

No `DATABASE_URL` or `.env` was used to make the backup. No other application/test database was
accessed.

## Stage 6 closeout checklist

- [x] Model and migration `0007` aligned; disposable upgrade/downgrade/re-upgrade verified.
- [x] Approval audit starts as `PROCESSING`, records terminal states, correlates a server UUID
      across audit row, response header and structured logs, and preserves `OUTCOME_UNKNOWN`.
- [x] Raw confirmation values remain encrypted at rest; LLM policy excludes `place_order`.
- [x] Exactly ₹2,000 does not require separate acknowledgement; amounts above ₹2,000 do.
- [x] Safety-filtered backend/frontend/static verification recorded above (including
      2026-12-25 provider error-body bound, exact frontend paise path, and development
      migration-target guard regressions).
- [x] Close the production config, streamed error parsing, retry deadline, preview race, frontend
      expiry, unknown-status refresh, prompt wording, and approval UX findings with regression tests.
- [ ] Resolve the consent attribution limitation below or record explicit product-risk acceptance.
- [ ] Revalidate a disposable PostgreSQL marker/token and run the added PostgreSQL
      concurrency/approval-audit tests; they were not executed in the 2026-12-25 pass.
- [ ] Exercise the complete BFF approval flow in an authorized browser session; no real placement
      is part of this checklist without a separately approved test account and test order.
- [ ] Implement genuinely incremental assistant text only after a design can safely distinguish
      final prose from tool-call turns while preserving event persistence, replay, and reconnect.

### Remediated code-review findings

1. **Production configuration:** local settings continue to default to development; the Docker
   runtime image declares `APP_ENV=production`, so an omitted host variable cannot silently select
   development mode. Production settings reject missing/placeholder secrets, invalid Genie
   encryption keys, insecure cookies, loopback origins, and the default database URL. Deployments
   must still inject reviewed values through the host's secret manager and explicitly retain
   `APP_ENV=production` in the service configuration.
2. **Streamed provider error responses:** streamed non-2xx responses are consumed with a
   per-chunk byte cap independent of `Content-Length`; declared oversized bodies are not
   read and the response stream is closed when the cap is reached. The streaming attempt
   deadline also bounds slow error reads. Malformed/non-JSON or truncated bodies retain
   safe typed errors; raw provider text and API credentials are not copied to safe errors.
3. **Streaming retry deadline:** retry attempts use the remaining three-second retry window as
   their request timeout, honor bounded `Retry-After`, and stop after output/tool activity. The
   initial provider attempt is outside the retry window; the total retry phase is bounded.
4. **Preview concurrency:** preview capture locks the existing owner row before insertion and
   supersession, serializing even the first preview when no active preview row exists. This adds
   no schema change. PostgreSQL-specific concurrent coverage was added but is not run in an
   environment without a revalidated disposable-database marker.
5. **Frontend expiry:** pending approval and high-value acknowledgement both fail closed on an
   invalid or elapsed timestamp and recheck the deadline on the final dialog action. Backend
   expiry enforcement remains authoritative.
6. **Unknown outcome refresh:** `OUTCOME_UNKNOWN` offers only an authenticated owner-scoped GET of
   the persisted pending-order state. It does not retry placement, invoke `track_order`, or advance
   order lifecycle. If the state remains unknown, the UI says manual resolution is required.
7. **Prompt/policy:** model instructions now distinguish preview from trusted approval. `place_order`
   remains absent from model-visible tools; the model cannot approve or acknowledge, and
   conversational wording is not treated as approval.
8. **Approval UX tests:** mocked App tests cover preview, explicit confirmation, exactly ₹2,000,
   strictly-above-₹2,000 separate acknowledgement, authenticated BFF function selection, placement
   response rendering, and no placement action for terminal/unknown states.
9. **Provider error-body limit:** chunked or unknown/inaccurate `Content-Length` error
   bodies are bounded by bytes while streaming, closed after the cap, and still classified
   with sanitized error codes; the overall streaming deadline remains enforced.
10. **Frontend monetary precision:** API and SSE JSON parsing converts numeric `*_paise`
    literals to exact integer strings before `JSON.parse`; the formatter uses `BigInt` and
    rejects unsafe Numbers. Tests cover the actual SSE preview → `PendingOrder` → final
    approval dialog path above `Number.MAX_SAFE_INTEGER` and fractional rupee totals.
11. **Development migration target guard:** `MIGRATION_TARGET=development` accepts only
    loopback port 5432 database `twiggy_genie` without query overrides. Static validation
    cannot establish server/role identity; pre-migration identity review remains required.
12. **Stale PLACING and audit reconciliation:** a stale `PLACING` pending order transitions
    to `OUTCOME_UNKNOWN` only on owner-scoped read via a conditional update; terminal rows
    are never overwritten and placement is never replayed. `PROCESSING` audits reconcile
    only from persisted pending-order state on reads; ambiguous states stay unresolved.

### Unresolved streaming limitation

The OpenAI-compatible adapter parses provider SSE incrementally, but `build_agent_graph` buffers
normal text deltas until the provider turn completes and proves it contains no tool call. This
avoids exposing speculative assistant text that may precede a tool call; catalog-related prose is
also deliberately suppressed in favor of verified cards. The BFF persists and replays SSE events,
but assistant text is not currently delivered live as it is generated. Emitting provider deltas
before the tool-call decision would change visible output/error behavior and could disclose
intermediate tool-call text, so this pass leaves live assistant-text streaming unresolved rather
than making that safety-sensitive behavior fragile.

### Consent and audit limitation — unresolved

The BFF validates session, owner, Origin, CSRF, and action state. Those checks prove a request
came through an authenticated browser session; they do **not** prove the account holder
personally initiated the approval or establish human consent. A server-generated request ID is
for correlation only, not proof of consent. The application cannot resolve who operated the
browser from these signals; this remains an explicit unresolved audit/product limitation.
See `docs/DECISIONS.md`.

## Database backup and restoration instructions

### Create and verify a backup

For any future backup, provide the local target explicitly; do not source `.env` or use
`DATABASE_URL`. Verify identity with `psql` before dumping, use a new filename, and make
creation exclusive so an existing archive cannot be overwritten:

```sh
psql -X -w -h 127.0.0.1 -p 5432 -U <approved_role> -d <approved_database> \
  -At -F '|' -c "SELECT current_database(), inet_server_addr()::text, inet_server_port(), current_user"

umask 077
set -C
pg_dump --no-password --format=custom --host=127.0.0.1 --port=5432 \
  --username=<approved_role> --dbname=<approved_database> > <new_backup_file>
pg_restore --list <new_backup_file> >/dev/null
```

Check and report the archive's exact size and restrictive permissions. Keep it outside the
repository and do not print credentials or connection strings.

### Restore only to a newly created, approved target

1. Verify the source archive with `pg_restore --list`.
2. Have the target database name reviewed and confirm it does not already exist. Create a new,
   isolated target only after separate authorization; confirm host, port, database, and role
   before connecting.
3. Restore without `--clean` or `--create` and without targeting any existing application
   database:

```sh
pg_restore --no-password --no-owner --no-privileges --exit-on-error \
  --host=127.0.0.1 --port=5432 --username=<approved_role> \
  --dbname=<newly_created_empty_database> <verified_backup_file>
```

4. Verify the restored revision and table counts using read-only queries. Do not restore over
   `twiggy_genie`, `twiggy_genie_test`, `schedulai`, or any hosted database without separate
   target review and explicit authorization.

These instructions do not authorize a restore or database creation.

## Migration `0007` — prepared, not executed

Preconditions already verified for this review: local `twiggy_genie` is at `0006`; expected
parent tables exist; audit table is absent; the custom-format backup above is verified. After a
separate approval, re-verify target identity and revision, then execute exactly:

```sh
DATABASE_URL='postgresql+psycopg2://krishgupta@127.0.0.1:5432/twiggy_genie' \
MIGRATION_TARGET=development \
uv run --frozen --python 3.12 alembic -c backend/alembic.ini upgrade 0007
```

Then run read-only identity and `alembic_version` queries and confirm revision `0007`, the
`genie_approval_audit` table, its constraints/index, and four `RESTRICT` foreign keys. Do not
run a downgrade. **This command was prepared only and has not been executed.** Do not substitute
`upgrade head` without re-reviewing the migration chain.

The separate hosted production migration job uses `APP_ENV=production`,
`MIGRATION_TARGET=production`, a reviewed hosted target and `upgrade head`; that is not
authorized here. The production migration guard checks mode and target shape but cannot prove
provider ownership, project, or region.

## Required deployment environment checklist

Inject only through the host's environment/secret manager; never bake secrets into image layers,
Docker build arguments, frontend variables, source, logs, or chat.

| Variable | Release requirement |
|---|---|
| `APP_ENV` | Set explicitly to `production` in the host configuration. The production Docker image defaults to production; local application settings still default to development for developer convenience. |
| `DATABASE_URL` | Reviewed dedicated PostgreSQL target, TLS where supported; never a test/local default. |
| `TOKEN_SECRET` | Fresh non-placeholder secret, at least 32 characters. |
| `RATE_LIMIT_HMAC_SECRET` | Separate fresh non-placeholder secret, at least 32 characters. |
| `GENIE_TOKEN_ENCRYPTION_KEY` | Base64 encoding of exactly 32 random bytes; preserve securely for existing sessions. |
| `GENIE_COOKIE_SECURE` | `true` in production. |
| `GENIE_ALLOWED_ORIGINS` | Exact HTTPS browser origin(s), no wildcard/path. |
| `GENIE_MCP_URL` | Internal MCP URL matching the selected listen port. |
| `MCP_ALLOWED_HOSTS` | Exact internal and public MCP host/port values; test external clients. |
| `MCP_ALLOWED_ORIGINS` | Exact allowed origins; no wildcard. |
| `TRUSTED_PROXY_PROVIDER` | `none` until an ingress peer boundary is verified; Render mode only with exact trusted peers. |
| `TRUSTED_PROXY_PEER_IPS` | Empty with `none`; exact confirmed IPs only for a reviewed provider mode. |
| `PORT` | Match the hosting platform and `GENIE_MCP_URL`. |
| `GENIE_LLM_PROVIDER` | `unconfigured` means Genie chat is unavailable. Set `openai_compatible` only after provider/terms/spend approval. |
| `GENIE_LLM_MODEL` | Exact authorized model ID. |
| `GENIE_LLM_API_KEY` | Backend secret-manager value only. |
| `GENIE_LLM_BASE_URL` | Exact authorized compatible API base URL. |
| Session, timeout and rate-limit settings | Review defaults for `GENIE_SESSION_TTL_HOURS`, `GENIE_SESSION_IDLE_TIMEOUT_MINUTES`, `GENIE_MCP_TIMEOUT_SECONDS`, `GENIE_LLM_TIMEOUT_SECONDS`, `TOKEN_LIFETIME_HOURS`, `EVAL_TOKEN_LIFETIME_HOURS`, and rate-limit variables. |

The web process must remain one instance/one Uvicorn worker until SSE turns and MCP lifecycle
state are moved to shared durable infrastructure. Keep proxy buffering disabled and idle/read
timeout above the 15-second SSE heartbeat. `/health/ready` currently checks database
connectivity only; it does not prove model or public MCP readiness.

## Approval and security release tests

- [ ] Preview only: no placement call/order creation/cart clear; pending preview remains owner-scoped.
- [ ] Model schema/policy never exposes or executes `place_order`.
- [ ] Approval and high-value acknowledgement require authenticated session, exact owner, Origin,
      and CSRF; caller IDs do not establish consent.
- [ ] Exactly ₹2,000 places after ordinary approval; ₹2,000.01 requires a separate acknowledgement.
- [ ] Duplicate and concurrent approvals produce at most one placement call/order.
- [ ] Expired/superseded previews reject; cart/price/confirmation mismatch rejects.
- [ ] `OUTCOME_UNKNOWN` is preserved and never automatically retried.
- [ ] Confirmation values remain encrypted at rest and absent from logs, public events, and frontend payloads.
- [ ] Request ID matches audit row, response header, and structured logs; it is not treated as consent.
- [ ] Audit-finalization failure does not conceal an already-confirmed placement result.
- [ ] Cross-user reads/actions fail; rejection never places.
- [ ] Run against isolated DB/test fixtures only; do not invoke live MCP mutations for these checks.

## Live Gemini compatibility checklist — not yet run

- [ ] Approve provider, region/data terms, account quota, billing, model, and maximum spend.
- [ ] Keep the key in the backend secret manager; never use `VITE_*`, source, build args, or logs.
- [ ] Fix/verify streamed non-2xx error parsing and total retry/timeout bounds first.
- [ ] With an authorized test account, test non-streaming text, streaming text, fragmented tool
      calls, malformed/incomplete streams, auth/rate-limit/provider errors, and bounded recovery.
- [ ] Verify the exact provider's streamed function-call format. Gemini OpenAI-compatible combined
      streaming + tool-call support has not been demonstrated by the reviewed documentation.
- [ ] Start with safe read-only tools; do not test a real placement without separate approval and
      a dedicated test account/order.
- [ ] Verify prompt-injection, allergy/diet/budget, one-question, and explicit-approval behavior;
      report functional and safety results separately.

## Production smoke-test checklist — only after deployment approval

- [ ] Confirm immutable release commit/image digest and exact host, project, region, and database.
- [ ] Check `/health/live`, database-only `/health/ready`, root SPA/static assets, API error routing,
      docs policy, and reserved `/api`, `/health`, `/mcp` paths.
- [ ] Verify `/mcp` rejects missing/invalid bearer tokens and accepts the approved client host/origin.
- [ ] Verify cookie is `HttpOnly`, `Secure`, `SameSite=Lax`; cross-origin POST without valid Origin/CSRF
      fails; logout revokes the session/token.
- [ ] Verify safe logs contain no credentials, bearer/session tokens, cookies, CSRF secrets, addresses,
      or confirmation IDs.
- [ ] Verify SSE heartbeat, no proxy buffering, replay cursor/idempotency, and graceful shutdown within
      the host timeout on exactly one worker/instance.
- [ ] Use an authorized non-mutating test journey first. Test approval only with an isolated test account,
      explicit displayed total, and a separately approved test order; verify no retry on unknown outcome.
- [ ] Confirm backup/restore recovery procedure and support contact before accepting customer data.

## AI walkthrough preparation checklist

- [ ] Explain why the Stage 4 confirmation stays server-side and encrypted; distinguish confirmation ID
      from the owner-scoped pending-order reference.
- [ ] Explain why the model cannot call `place_order`, how the authenticated BFF approval action works,
      and why the backend still cannot prove who physically initiated the browser request.
- [ ] Explain exact ₹2,000 vs strictly-greater-than-₹2,000 acknowledgement behavior.
- [ ] Explain `PROCESSING`, terminal audit outcomes, correlation ID, and `OUTCOME_UNKNOWN` with no replay.
- [ ] Walk through an actual recorded eval failure/fix, one-question policy, and unresolved live Gemini/
      production verification limits; do not claim an unrun capability.

## Remaining blockers and next steps

1. Revalidate a disposable PostgreSQL database marker/token and rerun the PostgreSQL
   concurrency/approval-audit tests before claiming PostgreSQL concurrency coverage in the
   release candidate; do not reuse the previously recorded database without current proof.
2. Obtain separate approval for local development migration `0007`; execute only the
   prepared command after re-verifying the redacted local target identity and revision.
3. Exercise the complete BFF approval flow in an authorized staging browser session;
   verify reverse-proxy buffering/timeouts, SSE delivery, trusted-proxy identity, and
   exactly-₹2,000 vs above-₹2,000 behaviour. Staging and live behavior are not verified.
4. Resolve or explicitly accept the consent-attribution limitation: session/Origin/CSRF and
   request UUIDs prove request context, not who operated the browser or personal consent.
5. Resolve live assistant text only with a design that preserves the tool-call/catalog
   safety boundary, event ordering, persistence, replay, and reconnect.
6. Select a provider/host and obtain explicit authorization before creating resources,
   secrets, paid provider requests, hosted migrations/seeds, or deployment. Verify live
   provider streamed tool-call compatibility and maximum spend separately.
7. Run authorized release checks against the exact immutable candidate and update
   `docs/PLAN.md` with actual evidence. No commit, push, merge, or deployment is part of
   this checklist.
