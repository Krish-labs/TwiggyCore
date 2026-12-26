# Round 2 requirement verification matrix

Statuses describe local evidence only unless explicitly marked `LIVE VERIFIED`. Deployment
assets and route precedence have local checks; the image was built and smoke-tested locally,
but no host or public URL has been verified, so nothing below is live-verified.

| Participant-provided requirement | Frontend implementation | Automated test | Live-link verification procedure | Status | Evidence | Limitation |
|---|---|---|---|---|---|---|
| Individual participation | This repository contains a working UI and technical walkthrough material. | None can prove individual participation. | Participant explains and demonstrates the work in the official walkthrough. | BLOCKED | Project changes and walkthrough guide are present. | Authorship/participation is an evaluator judgement, not an application behavior. |
| Any technology stack and AI coding tool are allowed | React 19, TypeScript, Vite, Vitest, and React Testing Library are used. | Frontend suite and production build. | Open the public live link in an incognito browser and exercise the demo flow. | LOCALLY VERIFIED | `frontend/package-lock.json`, passing tests, typecheck, build. | Public app is not deployed or available for verification. |
| Participant must understand every line of submitted code | Code is kept in small API, streaming, UI, and test modules; walkthrough guide maps the flow. | No automated test can verify understanding. | Participant explains the client, cookie/CSRF boundary, SSE replay, and order approval in the walkthrough. | IMPLEMENTED | [`ROUND2_WALKTHROUGH.md`](ROUND2_WALKTHROUGH.md). | The participant still needs to review and personally explain the code. |
| Evaluation is requirement-by-requirement | This matrix records each official item and evidence state. | Matrix is reviewed with frontend tests and build output. | Evaluator verifies each row against the public app and walkthrough. | IMPLEMENTED | This document. | No evaluator or live-link result is available yet. |
| Mandatory requirements receive credit only when they work on the public live link | Local frontend is built into the same-origin FastAPI deployment image. | Route precedence, static asset, SPA route, backend health/docs, and protected `/mcp` tests; frontend tests/build; local Docker image build and container route smoke. | Deploy separately, then test in a fresh browser: session, search, menu, cart, preview, approval, tracking. | BLOCKED | `Dockerfile`, `backend/app/main.py`, `backend/tests/test_deployment_config.py`; local image `twiggy-genie:local`. | No public URL or deployment exists. |
| Project evaluation contributes 50% | Functional product path is implemented against existing BFF contracts. | Frontend tests, TypeScript check, production build. | Evaluator follows the complete ordering flow on the public app. | LOCALLY VERIFIED | See test and build results in the implementation report. | Complete real BFF/model flow and public link are unverified. |
| AI walkthrough contributes 50% and is approximately 20 minutes | A 20-minute technical walkthrough outline is prepared. | Not applicable. | Participant presents the guide and answers questions. | IMPLEMENTED | [`ROUND2_WALKTHROUGH.md`](ROUND2_WALKTHROUGH.md). | The walkthrough has not been delivered. |
| Submission deadline is December 27, 2026, 11:59 PM IST | Not an application behavior. | Not applicable. | Confirm the submission is live before the supplied deadline. | IMPLEMENTED | Deadline recorded from the participant-provided brief. | No submission or deployment action was taken. |
| Production topology supports the implemented long-running SSE and MCP architecture | One container runs FastAPI and same-origin static files with one Uvicorn worker; root MCP mount remains last. | Automated route-order regression tests; Docker build and local container route smoke passed. | Verify one instance, one worker, MCP, SSE proxy headers/timeouts, reconnect and approval on the selected host. | LOCALLY VERIFIED | `Dockerfile`, guarded `SPAFallbackRoute`, `/health/ready` health check. | Provider/proxy not selected; SSE reverse-proxy behavior and graceful shutdown remain NOT VERIFIED live. |

## Deployment evidence as of 2026-12-23 18:42 IST

- Branch `stage-6-genie`, current checkpoint `3c8e731` (`Add secure Render proxy support
  and staging runbook`); working tree was clean before this documentation update. No
  commit, push, migration, seed, or deployment was performed. The branch has no upstream;
  GitHub status could not be checked because DNS resolution failed.
- Official dataset manifest/checksums and JSON/CSV parity passed locally: 120 restaurants,
  3,000 dishes, 40 intents, 6 cities (20 restaurants each), 3,133 known allergen
  associations, and 6 suspicious restaurant descriptions flagged for audit. This is not
  evidence of hosted data.
- Local same-origin route tests verify static assets, SPA fallback, `/health/live`, `/docs`,
  `/openapi.json`, missing asset 404, and unauthenticated `/mcp` returning 401 through the
  existing MCP auth middleware.
- Render account access was not available for inspection: the Render CLI is absent and
  browser permissions were unavailable. Network access to GitHub failed DNS resolution.
  Local Docker build and route smoke passed. No provider resource or public link was
  selected; cookie-on-HTTPS, production MCP/SSE behavior, model connectivity, and the
  complete public ordering journey are unverified. No deployment or live-link requirement
  is marked `LIVE VERIFIED`.
- `GENIE_LLM_PROVIDER` remains unconfigured. No paid model calls were made.
