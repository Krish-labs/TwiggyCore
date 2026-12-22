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

## Stage 6: Evals and hardening

- [ ] Eval runner for at least 25 of the 40 intents; start with 3 to 5 and grow
- [ ] Report functional success and safety success separately, plus violations, tool calls, latency, cost
- [ ] Raw results and config saved in `evals/results/`
- [ ] Adversarial suite: injected text (ignore diet, change address, skip confirmation), allergens, diet, budget, confirmation integrity, authorization
- [ ] Record **one real eval failure and the fix** in `DECISIONS.md`

**Done when:** one command reproduces the table and the human has run it personally.

---

## Stage 7: Genie agent and frontend

- [ ] Agent uses MCP tools only
- [ ] Multi-turn edits ("make it two", "swap the paneer for something less spicy")
- [ ] Clarifying-question rule implemented and recorded: use profile first, ask at most one question
- [ ] Explicit-approval rule: only a clear "yes" places the order; edits force a new preview
- [ ] Streaming replies with tool-call trace (G1) and live cart panel
- [ ] Conversation tests: stale confirmation, ambiguous intent, vague "looks good"
- [ ] Re-run evals through Genie and compare to direct-MCP numbers

**Done when:** a conversation orders food with a preview and an explicit "yes".

---

## Stage 8: Polish and submission

- [ ] README: setup, `.env.example`, test logins, **feature status table**, real eval results, **AI usage log**
- [ ] `ARCHITECTURE.md`: diagram (guardrails below MCP), data model, trade-offs
- [ ] Lint and tests runnable with one documented command (CI optional)
- [ ] Optional: G2 preference memory, G3 live tracking, then bonuses only if core is solid
- [ ] Check: repo public, created after the unlock time, with meaningful commits on at least five calendar days, no secrets in history, live link works in **incognito**, required endpoints and tool names unchanged
- [ ] Write the 3-line summary (max 600 characters) last, claiming only what works
- [ ] Walkthrough prep: why the confirmation id lives in code, how the agent decides to ask vs act, one eval failure and its fix

---

## Per-session kickoff prompt

> Read AGENTS.md, docs/BRIEF.md and docs/PLAN.md. We are on Stage N. Propose a plan and the list of files you will change. Do not write code until I approve.
