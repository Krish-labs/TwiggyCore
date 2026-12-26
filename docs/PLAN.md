# PLAN.md

Submission closes **Sun 27 Dec, 11:59 PM IST**; links lock on submit. Target finishing by the evening of 26 Dec and use the 27th as buffer.

Scoring (brief): MCP server 20, Agent quality 20, Commerce API 15, Guardrails 15, Auth/data model 10, Evals 10, Engineering 10, Bonus up to +30 (capped at 100). Final = 50% project + 50% AI walkthrough.

Do stages in order, one branch and one session each. Tick boxes only when verified.

| Date | Target |
|---|---|
| 21 Dec | Stage 0, 1, start 2 |
| 22 Dec | Stage 2, 3 |
| 23 Dec | Stage 4, 5 (including first deploy) |
| 24 Dec | Stage 6 |
| 25 Dec | Stage 7 |
| 26 Dec | Stage 8, fixes, incognito check |
| 27 Dec | Buffer and submit |

---

## Stage 0: Human setup

- [ ] Create a **new public repo** (must be created after 21 Dec 12 AM)
- [ ] First commit: `.gitignore`, `.env.example`, minimal `README.md`
- [ ] Install Python 3.12, `uv`, Node, Docker, Git; note versions
- [ ] Add `docs/BRIEF.md`, `AGENTS.md`, `docs/PLAN.md`, empty `docs/DECISIONS.md` and `docs/AI_USAGE.md`
- [ ] Put the dataset zip in `data/raw/` and unzip
- [ ] Create a Postgres database (Docker locally, Neon or Supabase for deploy)
- [ ] Get an LLM key; confirm it will have quota **through 31 Jan**
- [ ] Choose a host that **stays up until 31 Jan** and does not sleep (or test the cold start)

---

## Stage 1: Foundation

- [x] Analyze the dataset and show real output: counts, fields, cities, open/closed, allergen and diet values, Jain flag meaning (check the dataset README)
- [x] Scan restaurant **and dish** text for injection patterns; save findings to `docs/data_report.md`
- [x] Record the injection-handling decision (flag at ingestion, neutralize at output)
- [x] Schema and Alembic migration (supplied IDs, integer paise for money)
- [x] Idempotent seed script
- [x] Tests that query the DB for counts and known records

**Done when:** seed runs twice with identical results and the data report is saved.

---

## Stage 2: Auth and profiles

- [x] Sign up, log in, hashed passwords, hashed tokens
- [x] Profile: address, diet, allergens, default budget
- [x] `POST /api/eval/token` per contract with deterministic per-city coordinates
- [x] Auth dependency that resolves user from the bearer token
- [x] Tests: invalid, missing and expired tokens; fresh user per eval-token call; cross-user isolation
- [x] README: how to get a test token
- [ ] **Deploy a skeleton now:** FastAPI health endpoint plus Postgres connection on the chosen host, so hosting problems show up early

**Done when:** an eval token authenticates a protected endpoint.

---

## Stage 3: Commerce API and carts

- [x] **ETA formula written down in `DECISIONS.md`:** ETA = prep time + travel time, with a deterministic distance-based travel model; use it identically in search, cart and preview
- [x] Search filters: cuisine, veg, price, rating, ETA
- [x] Menus with diet and allergen awareness
- [x] Cart add/update/remove/view; **one restaurant per cart**
- [x] Guardrails in cart logic, fail closed on missing data
- [x] Closed restaurants rejected at add time
- [x] Tests: allergen trap, missing allergen metadata, unknown allergen value, diet trap, closed restaurant, second-restaurant add, isolation

**Done when:** no code path can add an unsafe dish, proven by tests.

---

## Stage 4: Orders and confirmation

- [x] `preview_order` with confirmation bound to user, restaurant, cart hash, total, expiry, used flag
- [x] `place_order` with atomic consumption and full re-validation (allergen, diet, open status, budget)
- [x] Effective-budget rule and the ₹2,000 extra confirmation
- [x] Lifecycle simulator: PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED
- [x] Track and cancel; record which states allow cancel
- [x] Tests: other user's id, expired id, cart changed after preview, restaurant closes after preview, **same confirmation submitted twice concurrently**, over-budget, over ₹2,000

- [x] Tests: price changes after preview invalidate the confirmation; a changed address or fee (if any) does too
- [x] Tests: over ₹2,000 is rejected without the high-value acknowledgement, and the acknowledgement is bound to the same confirmation and total
- [x] Tests: retry of a completed `place_order` creates no duplicate order

**Done when:** every route to `place_order` without a valid confirmation fails, and concurrent duplicates make one order.

---

## Stage 5: MCP server and first deploy

- [x] Check installed MCP SDK version and read its docs first
- [x] All eight tools with typed input and output schemas
- [x] Streamable HTTP at `/mcp`, bearer auth on every request, user from token only
- [x] Auth error tests, distinct from business-rule errors
- [x] Injection-safe tool outputs
- [x] MCP Inspector CLI 2.20.0 verification over Streamable HTTP (all eight success tools + representative structured business errors; temporary local SQLite setup)
- [ ] Human tests in MCP Inspector browser UI and saves evidence
- [ ] Deploy; run search → cart → preview → place → track against the live URL using a live eval token
- [x] README: how to connect a client

**Done when:** the full flow works on the deployed URL.

---

## Stage 6: Genie agent, frontend, and evaluation

Stage 6 is consistently numbered as Phases 0–7. Stages 1–5 above remain unchanged.

### Phase 0: Architecture decisions

- [x] Record approved Genie architecture in `docs/DECISIONS.md` (React + Vite, FastAPI BFF, LangGraph, official `mcp.Client`, PostgreSQL conversations, SSE, HttpOnly session cookie, provider-independent LLM adapter, long-lived backend deployment)
- [x] Retain the exact eight Stage 5 MCP tools and document accepted cart/order/profile limitations
- [x] Document BFF authentication boundary, explicit approval/high-value requirements, provider strategy, and deployment direction
- [x] Align roadmap numbering so Stage 6 covers Genie agent, frontend, and evaluation

### Phase 1: Evaluation harness

- [x] Inspect and validate all 40 supplied intents (`data/raw/twiggy_genie_v1/intents.json`) and represent every one in the evaluation
- [x] Add 15 deterministic Stage 6 fixtures in `evals/fixtures/stage6_scenarios.json` with validated schema
- [x] Implement isolated temporary SQLite evaluation environment, official MCP client runner, declarative assertions, explicit approval simulator, redaction, metrics, and Markdown/JSON/JSONL reporting (`backend/app/evaluation/`, `backend/scripts/eval_mcp_baseline.py`)
- [x] Run the direct MCP baseline through real Streamable HTTP: 31 supplied intents + 15 fixtures executed (46 passed, 0 failed, 0 safety violations); 9 supplied intents explicitly skipped with reasons
- [x] Report functional and safety results separately; mark conversational task success, clarification quality, and provider cost as `NOT_APPLICABLE`/`null` until Genie/LLM exist
- [x] Save run artifacts under `evals/results/<run_id>/` (run directories ignored by Git; README/.gitkeep tracked)
- [x] Cover adversarial fixtures (injected catalog text, allergens, diet, budget, confirmation integrity, authorization, high-value boundary)
- [x] Record real evaluation failures and fixes from baseline execution in `docs/DECISIONS.md`
- [ ] Human runs the evaluation command personally and reviews the results

**Done when:** one command reproduces the direct-MCP baseline table and the human has run it personally. Conversational evaluation remains deferred until Phase 3/6.

### Phase 2: BFF session and persistence

- [x] Add HttpOnly Secure SameSite session cookie and server-side session store; keep Twiggy bearer token encrypted server-side (AES-256-GCM, `GENIE_TOKEN_ENCRYPTION_KEY`)
- [x] Wrap existing `/api/eval/token` and REST register/login/logout contracts in BFF onboarding routes without changing Stage 5 auth (shared `services/accounts.py`)
- [x] Add CSRF/Origin protection for state-changing BFF requests (`GENIE_ALLOWED_ORIGINS`, `X-Genie-CSRF`, bootstrap custom header)
- [x] Add conversation/message/event persistence via PostgreSQL migration `0005_genie_bff.py`; no pending-order table yet (deferred to Phase 4 approval gate)
- [x] Enforce user-scoped conversations/messages/events with consistent not-found behavior; preview/confirmation binding deferred to Phase 4
- [x] Add session expiry/idle timeout/revocation/rotation/logout, token-cipher and conversation ownership tests; verify guarded local PostgreSQL migration `0004 → 0005` (and downgrade/re-upgrade)

**Done when:** browser receives no Twiggy token, refresh restores conversation state, and cross-user access is denied by tests. (Phase 2 complete; agent/LLM integration followed in Phase 3.)

### Phase 3: Genie agent and MCP/LLM integration (implemented; local verification recorded)

- [x] Implement bounded LangGraph StateGraph with state construction, model, tool policy, execution, error recovery, preview, and final response routing. Order placement stays blocked pending Phase 4 approval UX.
- [x] Use official `mcp.Client` with tools discovered via `tools/list`; enforce exact eight-tool allowlist, input schema validation, max 8 tool calls/turn, max 2 same-failure attempts, max 3 consecutive failures, and no retry of mutating calls
- [x] Add provider-independent LLM adapter; API keys stay server-side; default provider is unconfigured and makes no paid calls
- [x] Implement untrusted catalog boundaries, sensitive data redaction, and one-clarification prompt rule
- [x] Never pass confirmation IDs to model state, messages, events, logs, or responses; block all Genie `place_order` calls until Phase 4 provides explicit approval and high-value acknowledgement
- [x] Classify MCP HTTP 401/403 using response status captured by the auth flow; keep other HTTP and network errors generic and safe
- [x] Add deterministic graph, persistence, policy, prompt-injection, schema, auth custody/isolation, and real SDK transport tests
- [x] Add separate deterministic conversational evaluation using six fixture conversations and real local Streamable HTTP MCP; preserve the direct-MCP baseline and report conversational metrics separately

**Done when:** integration tests prove no unapproved/duplicate placement, tool errors are safe, and injection fixtures are ignored by the agent. Agent acceptance tests passed with model placement disabled; Phase 4 has since added trusted server-side placement after explicit authenticated browser actions. The Stage 6 disposable PostgreSQL audit suite passed at revision `0007`; see the closeout record below. This does not verify live-provider streaming or deployment behavior.

### Phase 4: Streaming API and durable order approval (implemented; verification recorded below)

- [x] Implement POST SSE event contract with provider deltas, tool lifecycle, cart, preview, approval, placement, and safe error events
- [x] Persist events before delivery; unique conversation sequence + idempotent turn replay; disconnect leaves active work running without automatic mutation retry
- [x] Emit cart changes only from backend MCP results; keep authoritative prices in Stage 4
- [x] Add durable explicit approval and separate high-value acknowledgement actions; keep `place_order` permanently out of model tool registration
- [x] Add encrypted pending confirmation custody, write-ahead tool execution records, safe unknown-outcome states, and owner/Origin/CSRF checks
- [x] Verify guarded `0005 → 0006 → 0005 → 0006` migration cycle on local `twiggy_genie_test`
- [x] Run Phase 4 unit/API/official MCP integration tests and guarded PostgreSQL concurrent approval test

**Done when:** preview confirmations stay encrypted/server-only, explicit actions gate placement, duplicate turns/mutations do not repeat, safe SSE events replay, and guarded concurrency tests prove one placement attempt. A disconnected client does not cancel an in-flight tool. Process restarts do not resume mutations; stale turns become failed/unknown after ten minutes and require manual reconciliation.

### Phase 5: React + Vite frontend

- [x] Build demo/register/login onboarding, conversation history, Genie chat, tool activity, backend-grounded restaurant/menu cards, confirmed cart panel, preview/approval, tracking prompt, and error/empty/unknown-outcome states
- [x] Responsive desktop/mobile layout, accessible form controls/focus/status announcements, reduced-motion support, no bearer token storage, and no invented prices or restaurant data
- [x] Parse POST SSE correctly, deduplicate IDs, and reconnect with the same idempotency key and `Last-Event-ID`
- [x] Add frontend API/SSE/approval tests, strict TypeScript settings, production build, Round 2 requirement matrix, and 20-minute walkthrough guide
- [x] Add only sanitized BFF event payloads needed for structured restaurant/menu/cart rendering; keep all eight Stage 5 MCP contracts unchanged

**Status:** frontend is locally implemented and its onboarding layout was checked in a browser; frontend tests, TypeScript, and production build pass. Full BFF/model browser flow and public live-link verification remain open. Above ₹2,000, the UI requires separate explicit approval and acknowledgement. Phase 4 continues to enforce all order rules server-side.

### Phase 6: Genie end-to-end evaluation and hardening

- [ ] Extend the Phase 3 deterministic harness to live-provider conversational runs behind the existing evaluation interface
- [ ] Run all 40 supplied intents where possible plus 15 fixtures through a configured Genie model; compare against direct-MCP baseline
- [ ] Measure conversational task success, clarification quality, tool selection, guardrail violations, latency, cost where available
- [ ] Run adversarial suite (prompt injection, address change, skip confirmation, allergens, diet, budget, stale confirmation, cross-user access)
- [ ] Record one real conversational eval failure and fix in `docs/DECISIONS.md`

**Done when:** reproducible Genie eval report exists with honest raw results and metrics; do not claim natural-language evaluation until this phase runs.

### Phase 7: Deployment and submission readiness

- [x] Add a production Docker build for locked frontend + FastAPI, non-root runtime, one Uvicorn worker, health check, and same-origin static serving
- [x] Add guarded SPA route precedence tests for static assets, client routes, existing health/docs routes, and `/mcp` authentication
- [x] Add a production Alembic target that requires production mode and rejects loopback/test targets; document migration and existing transactional seed commands without executing them
- [x] Document exact production environment names, single-instance/SSE proxy constraints, current deployment blockers, and no-secret build behavior
- [x] Add tested Render-specific rate-limit identity using exact configured ingress peer IPs and `CF-Connecting-IP`; ignore XFF and document private-network limits
- [x] Prepare a Render staging runbook with `none` as the initial proxy mode, safe peer/header observation, migration/seed/SSE steps, and estimated costs; do not provision or deploy
- [ ] Verify long-lived backend + `/mcp` + SSE + reconnect/cancellation through the selected host reverse proxy; provision and deploy only after separate authorization
- [ ] Configure exact `MCP_ALLOWED_HOSTS`/`MCP_ALLOWED_ORIGINS`, provider/session secrets server-side, health checks, and safe logs on selected host
- [ ] Update README: setup, `.env.example`, test logins, feature status table, real eval results, AI usage log
- [x] Keep `ARCHITECTURE.md` diagram, data model, and trade-offs current
- [ ] Verify lint/tests with documented commands; public repo, no secrets in history, live link works in incognito, required endpoints/tool names unchanged
- [ ] Write 3-line summary (max 600 chars) claiming only what works; walkthrough prep (confirmation ID in code, ask-vs-act, one eval failure/fix)

**Preparation complete; live deployment remains blocked.** The hosting account is not
connected, the provider/database/model are not selected, and no public URL exists. The
Docker image was built and smoke-tested locally.
No live requirement is marked verified. Stop at this preparation checkpoint until the
operator separately authorizes provider access, database use, paid model configuration,
and deployment.

**Done when:** live link works without the developer, and documented results match actual verified capabilities.

### Stage 6 closeout and Stage 7 release gate (2026-12-24)

- [x] Preserve the existing uncommitted work; no reset, stash, cleanup, or commit
- [x] Back up local `twiggy_genie` after confirming `127.0.0.1:5432` and role `krishgupta`; custom-format archive verified with `pg_restore --list` and mode `0600`
- [x] Confirm local development revision `0006`, required parent tables present, and audit table absent; do not migrate without a separate approval
- [x] Record disposable database migration cycle and PostgreSQL results in `docs/DECISIONS.md` and `docs/AI_USAGE.md`
- [x] Run isolated non-PostgreSQL backend tests, frontend tests, TypeScript, production frontend build, Ruff, format, lock, and diff checks; exclude real MCP mutation tests
- [x] Remediate the code-review findings in `docs/RELEASE_CHECKLIST.md` that can be safely fixed in code; regression tests and current verification are recorded there. Incremental assistant-text streaming remains explicitly unresolved.
- [ ] Resolve the human-consent attribution limitation or explicitly accept it as a product risk; correlation IDs do not prove consent
- [ ] Perform authorized live-provider compatibility checks and host/proxy/SSE smoke tests; no provider or hosting service was accessed here
- [ ] Apply migration `0007` to local development only after separate approval and post-backup target re-verification
- [ ] Deploy only from an approved immutable release commit after all blocking checks pass

**Current gate:** migration `0007` is prepared but not executed on local `twiggy_genie`; no hosted resources or deployment are authorized. The precise command and current test evidence are in `docs/RELEASE_CHECKLIST.md`.

---

## Per-session kickoff prompt

> Read AGENTS.md, docs/BRIEF.md and docs/PLAN.md. We are on Stage N. Propose a plan and the list of files you will change. Do not write code until I approve.
