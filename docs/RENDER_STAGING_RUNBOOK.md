# Render staging readiness runbook

This is preparation only. No Render service, database, model provider, custom domain,
or deployment has been created. The source checkpoint is locally committed at
`3c8e731` (`Add secure Render proxy support and staging runbook`) on `stage-6-genie`;
the working tree was clean at review time. The branch has no upstream configured, and
GitHub reachability could not be verified because DNS resolution failed. Any push and
deployment require separate authorization.

## Proxy trust decision

Start with `TRUSTED_PROXY_PROVIDER=none` and leave `TRUSTED_PROXY_PEER_IPS` empty.
Render's current guidance recommends `CF-Connecting-IP` for public Cloudflare ingress,
but says private-network calls bypass Cloudflare and may supply that header themselves.
The app therefore requires an exact immediate socket-peer match as well as the Cloudflare
headers before using it. Render's reviewed public docs describe proxying and private
network behavior, but do not establish a stable inbound proxy peer IP list for this
service. Observing a peer address, even over several restarts, is not a guarantee that it
will remain stable. Do not use an IP range, wildcard, or all-private-address shortcut.

With `none`, Render's socket peer is the deterministic rate-limit identity. Requests
sharing an ingress peer can share a bucket and may throttle one another. This is safer
than trusting an unauthenticated forwarded value but does not provide per-visitor rate
limits. Keep Render mode disabled unless Render confirms a durable peer boundary or the
deployment architecture can enforce an equivalent exclusive ingress boundary.

## Render service configuration (when separately authorized)

- Create a Docker **Web Service** from the repository root so the root `Dockerfile`,
  `uv.lock`, and frontend build context are available. Use the approved source commit;
  do not deploy a working tree implicitly.
- Select the **Singapore** region for the web service and its PostgreSQL database. Render
  documents Singapore as a supported region. The service and database should share a
  region so the app can use the internal database connection.
- Set one continuously running instance. Disable autoscaling and keep the Dockerfile's
  single Uvicorn worker; SSE turns and MCP lifespan state are in-process. Do not use a
  Free instance for a live evaluator journey: Render documents sleep/spindown limitations
  for free web services and expiration for free Postgres.
- Set `PORT=10000` (Render's default web-service port). The Dockerfile reads `PORT` and
  starts exactly one Uvicorn worker. Set `GENIE_MCP_URL=http://127.0.0.1:10000/mcp`.
- Set Render's health-check path to `/health/ready`; it verifies database connectivity.
  `/health/live` is process-only.
- Keep automatic TLS. Use the assigned `*.onrender.com` hostname for the first staging
  pass. Set `GENIE_ALLOWED_ORIGINS` to that exact HTTPS origin, with no path or wildcard.
  If a custom domain is later separately approved, update the exact origin and MCP host
  lists together.
- Set `TRUSTED_PROXY_PROVIDER=none` for initial staging and leave
  `TRUSTED_PROXY_PEER_IPS` empty. Do not enable Render mode based only on observed IPs or
  the presence of `CF-Ray`.

## Billing, capacity and recovery notes

The estimate below uses the current public Render list prices reviewed on 2026-12-23.
The recommended planning sizes are one `1c-2g` web service (1 CPU, 2 GB RAM) and one
`0.5c-1g` Postgres instance (0.5 CPU, 1 GB RAM), both in Singapore. This is a sizing
proposal, not a capacity guarantee: the application has not been load-tested on Render.
Render bills paid compute by active time, and the 1-worker/1-instance architecture must
remain in place for the in-process SSE and MCP state.

Render's Hobby workspace is listed at $0/month. Its current list prices are $25/month for
the `1c-2g` web service and $19/month for `0.5c-1g` Postgres. Five GB of provisioned
Postgres storage is $0.30/GB-month, or $1.50/month. The resulting estimate is **$45.50
USD/month** before taxes and any usage outside included allowances. Using the FBIL
USD/INR reference rate of ₹92.9061 on 2026-12-23, this is approximately **₹4,227/month**;
the INR figure is a conversion estimate, not a Render charge. [Render pricing](https://render.com/pricing)
and [RBI current rates (source: FBIL)](https://rbi.org.in/home.aspx) are the references.

The Hobby workspace currently includes 5 GB monthly outbound bandwidth and 500 standard
build-pipeline minutes; listed overage rates are $0.15/GB and $5 per 1,000 standard
pipeline minutes. Two custom domains are included, but this proposal uses the assigned
`onrender.com` hostname and has no custom-domain cost. Prices, allowances and any taxes
can change. The account and billing configuration were not inspected. Render accepts
major credit and debit cards; its pricing FAQ says card verification can create a
refunded $1 USD transaction. No card was added and no charge occurred. [Render pricing
and billing FAQ](https://render.com/pricing)

Paid Render Postgres includes point-in-time recovery. Hobby currently has a three-day
recovery window; Pro and higher have seven days. Render retains logical backups for seven
days after creation. A point-in-time recovery creates a new database instance for
validation before switching the application. These are documented service terms, not
evidence of a database or backup having been created. [Render Postgres recovery and
backups](https://render.com/docs/postgresql-backups)

Gemini remains a candidate only. Google's current OpenAI-compatibility page documents
`/v1beta/openai/chat/completions` and separately shows streaming and standard function
calling examples. It does not demonstrate their combination in one streamed tool-call
request, which is the mode this adapter needs. Google's Interactions API documents
streaming function calls, but that is a different protocol and is not implemented by this
adapter. Therefore Gemini tool streaming is not verified and no Gemini model is recommended
for production yet. The current compatibility page uses `gemini-helium` in its examples;
Google's model catalog lists that exact ID. The pricing page currently lists the standard
paid rate as $1.50 per million input tokens and $7.50 per million output tokens (including
thinking), and shows a free tier with limited model access. These published rates do not
confirm this account's access, eligibility, quota, billing state, or actual charges. Free
tier content may be used to improve Google's products; paid-tier content is not used for
that purpose under Google's published terms. No provider was selected, configured, or
called. Keep `GENIE_LLM_PROVIDER=unconfigured` pending account review, compatibility
verification, terms review, usage limits, and explicit spend authorization. No LLM price is
included in the infrastructure estimate.

References: [Gemini API regions](https://ai.google.dev/gemini-api/docs/available-regions),
[OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai),
[model catalog](https://ai.google.dev/gemini-api/docs/models),
[Gemini API pricing and data-use tiers](https://ai.google.dev/gemini-api/docs/pricing), and
[streaming with function calls (Interactions API)](https://ai.google.dev/gemini-api/docs/streaming).

## Environment variables

Inject these as Render environment values/secrets; do not put credentials in source,
Docker build arguments, frontend build variables, shell history, or chat:

| Name | Staging value or handling |
|---|---|
| `APP_ENV` | `production` so deployed secret/cookie checks apply |
| `DATABASE_URL` | Render PostgreSQL internal host/credentials as `postgresql+psycopg2://...`, injected as a secret; never print it |
| `TOKEN_SECRET` | Fresh random secret of at least 32 characters |
| `RATE_LIMIT_HMAC_SECRET` | Different fresh random secret of at least 32 characters |
| `GENIE_TOKEN_ENCRYPTION_KEY` | Base64 encoding of exactly 32 random bytes |
| `GENIE_COOKIE_SECURE` | `true` |
| `GENIE_ALLOWED_ORIGINS` | Exact public HTTPS staging origin |
| `GENIE_MCP_URL` | `http://127.0.0.1:10000/mcp` |
| `MCP_ALLOWED_HOSTS` | Exact values for `127.0.0.1:10000` and the public staging hostname (including `:443` if sent by the client) |
| `MCP_ALLOWED_ORIGINS` | Exact permitted HTTPS staging origin(s), no wildcard |
| `GENIE_LLM_PROVIDER` | `unconfigured` for no provider calls; only use `openai_compatible` after provider and spend authorization |
| `GENIE_LLM_MODEL` | Empty while unconfigured; otherwise the exact authorized provider model identifier |
| `GENIE_LLM_API_KEY` | Empty while unconfigured; otherwise secret-manager value only |
| `GENIE_LLM_BASE_URL` | Empty while unconfigured; otherwise exact authorized provider endpoint |
| `TRUSTED_PROXY_PROVIDER` | `none` during initial staging and unless the peer boundary is established |
| `TRUSTED_PROXY_PEER_IPS` | Empty while provider is `none`; exact IPs only if Render confirms a durable boundary |
| `PORT` | `10000` |

Use the code defaults for `GENIE_SESSION_TTL_HOURS`,
`GENIE_SESSION_IDLE_TIMEOUT_MINUTES`, `GENIE_MCP_TIMEOUT_SECONDS`,
`GENIE_LLM_TIMEOUT_SECONDS`, `TOKEN_LIFETIME_HOURS`, `EVAL_TOKEN_LIFETIME_HOURS`,
`EVAL_RATE_LIMIT`, `AUTH_RATE_LIMIT`, and `RATE_LIMIT_WINDOW_SECONDS` unless a reviewed
reason requires changing them. Other validated Genie limits are listed in the README
production environment checklist.

`MIGRATION_TARGET` is only set for the one-off migration command; do not leave it set on
the web service. No migration or dataset seed is authorized by this runbook.

## Database migration and seed procedure

Before any future staging database write, verify the Render project, environment, region,
database identity, retention, access mode, and the redacted target separately. Use the
existing commands documented in [POSTGRES_TESTING.md](POSTGRES_TESTING.md). For migration,
use the database's internal Render connection details with the repository-required
`postgresql+psycopg2://` SQLAlchemy driver scheme, inject that reviewed URL into a
controlled one-off runner, and run:

```sh
APP_ENV=production MIGRATION_TARGET=production uv run --frozen --python 3.12 \
  alembic -c backend/alembic.ini upgrade head
```

After `upgrade head`, verify revision `0007` using a read-only query before seeding. The existing seed command is:

```sh
APP_ENV=production uv run --frozen --python 3.12 \
  python backend/scripts/ingest.py --data-dir data/raw/twiggy_genie_v1
```

Run seeding only from a controlled runner with the supplied data mounted read-only and
the same reviewed `DATABASE_URL` injected without printing it. Seeding deactivates rows
missing from the input dataset. Verify source manifest/version and target before running.

## Proxy observation procedure

Do not add a route that returns proxy addresses or headers. Keep `none` enabled throughout
observation.

1. Render's Uvicorn access log is configured by this repository's Uvicorn startup and
   includes the socket `client_addr`; use it to observe the immediate peer. Never infer
   trust from a client-supplied HTTP header.
2. To observe Cloudflare header presence and multiplicity, a reviewer may prepare a
   temporary staging-only middleware instrumentation change before a separately approved
   staging deployment. It must log only a request correlation value (`CF-Ray`), the
   socket peer, and counts/presence for `CF-Ray` and `CF-Connecting-IP`. If the actual
   `CF-Connecting-IP` value must be compared with a controlled tester's known egress IP,
   log it only for that single controlled test window, restrict access to staging logs,
   and delete/expire the diagnostic output promptly. Never log request bodies, cookies,
   `Authorization`, bearer/session tokens, or confirmation IDs. Do not retain ordinary
   visitor IPs for this test.
3. Exercise repeated requests from one controlled external client and a second controlled
   egress, recording whether header counts are exactly one and whether the connecting IP
   matches each tester. Repeat after a planned service restart and on separate days. Do
   not claim stability from a small sample; ask Render Support to confirm the socket-peer
   range and its stability for the selected region/service type.
4. Remove the temporary instrumentation before any normal use. Confirm logs no longer
   contain diagnostic fields. If peer addresses vary or Render cannot confirm their
   stability, leave `TRUSTED_PROXY_PROVIDER=none`; do not widen the allowlist.
5. If a future verified configuration is proposed, test spoofed `X-Forwarded-For`, a
   caller-supplied `CF-Connecting-IP`, absent/duplicate headers, private-network requests,
   and independent client rate-limit identities in staging before considering it.

Render's current [proxy guidance](https://render.com/articles/host-pocketbase-on-render)
states that public requests traverse Cloudflare and that private-network requests bypass
it. The [private-network docs](https://render.com/docs/private-network) describe shared
service connectivity. These facts do not authenticate `CF-Ray` or provide a stable source
peer list.

## Deployment and SSE verification

After a separate deployment approval, verify `/health/live` and `/health/ready`, then use
the same-origin frontend to create a demo session and conversation. Run a non-mutating
turn and confirm the browser receives persisted SSE events from
`POST /api/genie/conversations/{conversation_id}/messages/stream`. Verify events arrive
without proxy buffering and reconnect/replay retains the event ID and idempotency key.
For an order journey, use only a test account and require the separate approval and
high-value acknowledgement flow. Do not rely on test headers or model-generated approval.
Check that a completed mutation is not repeated after reconnect. Confirm `/mcp` still
requires bearer auth and the backend health/API paths are not replaced by the SPA.

Use an idle/read timeout above the 15-second SSE heartbeat. Record only pass/fail and
timing; do not paste session cookies, CSRF values, tokens, confirmation IDs, or customer
data into the report.

## Cost estimate (not a quote)

The itemized assumptions and current official price references are in “Billing, capacity
and recovery notes” above. The subtotal is an estimate, not a quote or confirmed charge.
Bandwidth/build overages, taxes, provider price changes, and the actual provisioned
resource sizes can change it. Paid LLM cost is not estimated because there is no selected
model or usage volume. No resources were created and no cost was incurred.
