# Round 2 technical walkthrough (20 minutes)

This guide describes the local Phase 5 client and its connection to the existing Genie BFF.
It does not claim a public deployment or live-provider run.

## Suggested timeline

| Time | Topic | Code to show |
|---|---|---|
| 0:00–1:30 | Product goal and architecture | README, architecture diagram |
| 1:30–4:00 | React layout and state boundaries | `frontend/src/App.tsx`, `frontend/src/styles.css` |
| 4:00–6:30 | Session onboarding, cookie, and CSRF | `frontend/src/api/auth.ts`, `frontend/src/api/client.ts` |
| 6:30–9:30 | Conversations and POST SSE parser | `frontend/src/api/conversations.ts`, `frontend/src/api/streaming.ts` |
| 9:30–11:30 | Replay, idempotency, and duplicate events | `frontend/src/api/streaming.ts`, turn handling in `App.tsx` |
| 11:30–13:30 | Restaurant/menu cards and cart snapshot | `CatalogCards` and cart panel in `App.tsx`; BFF events in `backend/app/services/genie_agent.py` |
| 13:30–16:00 | Preview and explicit approval | `OrderCard`, `frontend/src/api/approvals.ts`, `backend/app/services/genie_approvals.py` |
| 16:00–18:00 | Tests, accessibility, responsive design | `frontend/src/api/*.test.ts`, `frontend/src/order-card.test.tsx`, CSS media/reduced-motion rules |
| 18:00–20:00 | Limitations and deployment topology | `docs/ARCHITECTURE.md`, `docs/ROUND2_REQUIREMENTS.md` |

## Conditional live demonstration

The sequence below is a live demonstration only after a staging deployment has completed
and its public URL, configured model, HTTPS session behavior, MCP route, and SSE behavior
have been verified. At this checkpoint there is no public URL and no configured model.
Do not present a local test or mocked frontend response as a live deployment. If staging
has not passed those checks by walkthrough time, state that the public demonstration is
blocked and use code/tests to explain the intended flow without claiming a live result.

When the deployment is verified, open the recorded public HTTPS URL in a fresh/incognito
browser, complete demo onboarding, and then follow the sequence below. Use a controlled
test account and do not place a real paid order. For an order strictly above ₹2,000,
demonstrate the separate approval and high-value acknowledgement only in a safe test
scenario.

## Complete flow (after deployment verification)

1. Demo onboarding submits the existing `POST /api/genie/session/demo` contract. The
   browser includes `X-Genie-Request: 1`; the backend sets the HttpOnly cookie and returns
   safe profile fields plus a CSRF token. No Twiggy bearer token is sent to the browser.
2. The app lists or creates a conversation with the existing owner-scoped BFF endpoints.
   It loads persisted messages and events when selecting history.
3. A user turn is sent with `fetch` as a POST to the existing SSE route. The client creates
   one opaque idempotency key, parses persisted SSE events, appends deltas, and records the
   last event ID. A reconnect uses the same message/key and `Last-Event-ID`; it does not
   create a fresh turn.
4. The BFF emits sanitized MCP results for restaurant/menu cards and confirmed cart lines.
   The browser displays only returned fields. It does not call MCP directly, invent prices,
   or compute an authoritative order total. Restaurant/menu discovery is database-backed
   through the required MCP tools; there is no vector database or separate RAG layer.
5. An order preview shows the server-provided restaurant, line items, total, and expiry.
   At or below ₹2,000 there is one explicit approval action. Above ₹2,000, the first action
   moves the server state to acknowledgement-required; a separately clicked second action
   is then required.
6. The UI shows order success only after the BFF reports `PLACED`. An unknown outcome has
   no retry button. Tracking/cancellation requests are made through conversation tools and
   remain subject to backend rules.

## Security and hosting points to explain

- Session cookie is HttpOnly, Secure in deployment, and SameSite Lax. Fetch uses
  `credentials: "include"`.
- CSRF token is held only in in-memory React state and added to authenticated mutations.
- Bootstrap endpoints use the existing custom request header. The browser's Origin is
  checked by FastAPI.
- `place_order` is absent from LLM tool registration. Only the trusted backend approval
  service calls it through the official MCP client after the two required user actions.
- `Dockerfile` compiles the frontend and runs it with FastAPI in a Python 3.12 image. The
  application serves built assets with a guarded SPA fallback after API routers and before
  the root MCP mount; `/mcp`, `/api/*`, `/health/*`, `/docs`, `/openapi.json`, and `/redoc`
  are excluded. Uvicorn is configured for one worker, 90-second keep-alive, and 30-second
  graceful shutdown; set the host stop grace to at least 30 seconds.
- Configure exact allowed Origin and secure cookie settings on the backend. The proxy must
  pass long-lived POST SSE responses without buffering, preserve the no-buffer headers,
  and use a timeout longer than the 15-second heartbeat. No host/provider is selected.
- `APP_ENV=production` and `MIGRATION_TARGET=production` explicitly gate the documented
  Alembic command. It rejects loopback and the named test database. Review the redacted
  production target before running migrations; then run the existing transactional ingest
  script with the supplied dataset mounted read-only. Neither command was run against a
  hosted database.
- SSE workers are in-process. A disconnected browser can replay persisted events, but a
  backend restart does not resume active work. Ambiguous mutations become
  `OUTCOME_UNKNOWN` and must not be retried blindly.

## Known gaps to state plainly

- A full browser-to-BFF-to-provider conversation has not been exercised; automated UI tests
  use deterministic mocked fetch/SSE responses. No paid model call was made.
- No public link was deployed or tested. The mandatory live-link requirement remains open.
- The Docker image built and local route smoke passed. Route tests exercise static files,
  SPA fallback, backend health/docs, and MCP auth precedence; no production proxy was tested.
- The provider/model are unconfigured. A real live journey requires separately authorized
  provider settings and server-side secret configuration.
- The existing eight MCP tools do not provide cart removal or quantity reduction, profile
  editing, or latest-order discovery in a fresh conversation. The UI does not fabricate
  those operations.
- The Stage 4 confirmation cannot be revoked by rejecting a Genie preview; it remains
  unused and expires by its original backend rules.
