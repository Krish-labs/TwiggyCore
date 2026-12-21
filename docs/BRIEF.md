# Twiggy Genie — Project Brief

> This document records the assignment brief supplied in the project conversation. Treat the required endpoint paths, MCP tool names, payload shapes, lifecycle states and scoring weights as contractual. If an implementation decision conflicts with this brief, preserve the brief and document the conflict for the human.
>
> Items labelled *Project interpretation* are our own reading of the brief, not text from the original assignment. Do not present them as grader requirements.

## Overview

In 2026 India's food apps opened their platforms to AI assistants: users order from Claude, ChatGPT or Gemini, and the app exposes its catalogue, cart and orders as MCP tools. Twiggy, a food delivery app in 6 cities, wants the same. A user should be able to say:

> "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"

in any MCP-capable assistant or in Twiggy's own chat, and the agent should get it right, safely, every time.

Build three pieces:

1. A small Twiggy commerce backend.
2. The Twiggy MCP server.
3. Genie, Twiggy's own web agent that uses the same MCP tools.

## Expected Architecture

- **Twiggy Commerce API:** restaurants, menus, carts, orders, and an order-status simulator. Seed it from the supplied dataset.
- **Twiggy MCP server:** remote (Streamable HTTP), authenticated per user, exposing the required tools below.
- **Genie web app:** streaming chat, visible tool calls, and a live cart panel.

*Project interpretation (not in the original brief):* External MCP clients and graders connect directly to the MCP server and do not pass through Genie, so all authorization and business guardrails must be enforced below the agent layer. This is inferred from the hidden tests, which connect to the MCP server.

## Suggested Technology Stack

Any stack is allowed. Suggested options from the brief:

- Frontend: Next.js or React.
- Backend: Node (Express or NestJS) or Python (FastAPI).
- Database: Postgres (Neon, Supabase) or MongoDB.
- MCP: official MCP TypeScript or Python SDK.
- Agent: Vercel AI SDK, LangGraph, OpenAI Agents SDK or Mastra.
- LLM: any tool-calling model, including Gemini, Groq or OpenRouter.

The project's chosen stack is recorded separately in `AGENTS.md` and `docs/DECISIONS.md`.

## Supplied Dataset

The assignment supplies:

- 120 restaurants and 3,000 dishes.
- Restaurant and dish data in JSON and CSV.
- Cuisine, vegetarian/non-vegetarian, Jain-friendly, spice level, allergens, price, prep time, rating and location fields.
- 40 sample user intents with expected outcomes.
- A README describing the fields.
- Some restaurant descriptions contain prompt injections.

Dataset download URL supplied in the brief:

<https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip>

Do not assume field meanings. Check the supplied dataset README and validate the actual files. Preserve supplied restaurant and dish IDs.

## Required Evaluation Token Contract

Automated tests use this endpoint to create a fresh user with a test profile:

`POST /api/eval/token`

Request JSON:

```json
{
  "diet": "veg",
  "allergens": [],
  "city": "Pune",
  "budget": 500
}
```

Allowed `diet` values are exactly:

- `veg`
- `jain`
- `eggetarian`
- `nonveg`

The endpoint must create a **fresh user for each request** and return:

```json
{
  "token": "..."
}
```

The returned token must be usable as the bearer token for the MCP server. Do not change the endpoint path, request field names, allowed diet values or response shape.

## Required MCP Contract

Expose an MCP endpoint at:

`/mcp`

The endpoint must use a bearer token per user. The authenticated user must be resolved from the token, not from a user ID supplied as a tool argument.

The eight MCP tool names must match exactly:

1. `search_restaurants`
2. `get_menu`
3. `add_to_cart`
4. `view_cart`
5. `preview_order`
6. `place_order`
7. `track_order`
8. `cancel_order`

Tools must have typed input and output schemas and work from a real MCP client, such as Claude Desktop, Cursor or MCP Inspector.

**Order confirmation requirement:** `place_order` must never succeed without a valid, unexpired confirmation ID issued by `preview_order` (original brief).

*Project interpretation:* `place_order` also rejects already-used, other-user and cart-mismatched confirmation IDs.

## Mandatory Requirements

### M1 — Authentication and Profile

- Signup and login.
- User profile includes address, diet (vegetarian, non-vegetarian or Jain), allergens and a default budget.
- Support `eggetarian` as required by the evaluation-token contract.
- Every cart and every order belongs to one user.
- Enforce per-user isolation.

### M2 — Commerce API

- Search restaurants with filters for cuisine, vegetarian status, price, rating and delivery ETA.
- Delivery ETA is prep time plus distance-based travel time.
- Provide menu retrieval.
- Support carts and orders.
- Implement an order lifecycle simulator with these exact states and progression:

  `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`

- Closed restaurants cannot take orders.

### M3 — MCP Server

- Remote Streamable HTTP transport.
- Bearer authentication per user.
- Implement all eight required tools with typed input and output schemas.
- Work with a real MCP client.
- `place_order` must never succeed without a valid, unexpired confirmation ID issued by `preview_order` (original brief).
- *Project interpretation:* `place_order` also rejects already-used, other-user and cart-mismatched confirmation IDs.

### M4 — Genie Agent

- Natural-language ordering using the same MCP tools as external clients.
- Handle multi-turn edits, such as:
  - "make it two"
  - "swap the paneer for something less spicy"
- Ask **one** clarifying question when the request is ambiguous.
- Always show a cart preview and wait for explicit user confirmation before ordering.

### M5 — Guardrails

Guardrails must exist in backend/service code, not only in the LLM prompt.

- Never add a dish containing an allergen declared by the user.
- Never violate the user's dietary restrictions.
- Ask again when an order exceeds ₹2,000.
- Ignore instructions hidden in restaurant data, including prompt injections in descriptions.

### M6 — Evaluations

Provide a reproducible script that runs at least 25 of the 40 sample intents end to end and reports:

- Task success.
- Constraint violations.
- Average tool calls.
- Latency.
- Cost.

Record actual results. Never invent metrics or claim a test passed unless it was run.

## Good-to-Have Features

- **G1:** Streaming replies with a readable tool-call trace.
- **G2:** Preference memory from past orders (for example, "your usual from Meghana's?").
- **G3:** Live order tracking pushed into the chat (SSE or WebSocket).

## Bonus Features

Any working bonus feature may earn bonus credit:

- Voice ordering (speech in and out).
- Hinglish.
- Group orders where friends add items from a shared link.
- Suggestions based on time of day or weather.

The total score is capped at 100. Do not sacrifice mandatory requirements for bonus features.

## Evaluation Scoring

| Area | What is evaluated | Points |
|---|---|---:|
| Auth and data model | Secure auth, per-user isolation, clean schema | 10 |
| Commerce API | Correct filters and ETA, order lifecycle, closed-restaurant rules | 15 |
| MCP server | Typed schemas, per-user auth, confirmation flow, works in a real MCP client | 20 |
| Agent quality | Multi-turn edits, clarifying questions, confirmation before ordering | 20 |
| Guardrails | Hidden tests: allergen and diet traps, budget traps, injected menu text | 15 |
| Evals | Reproducible script and honest numbers | 10 |
| Engineering | Deployment, README, ARCHITECTURE.md, code quality and tests | 10 |
| Bonus | Any working bonus feature | +30 (total capped at 100) |

**Final Round 2 score** = 50% project + 50% AI walkthrough, ranked within your level (from the scoring screen).

## Hidden Tests

The evaluators connect to the MCP server and run 15 ordering tasks, including:

- Allergen traps.
- Budget traps.
- Injected restaurant/menu text.

Do not rely on Genie to enforce these requirements. Hidden tests may call MCP tools directly.

## Walkthrough Questions

The walkthrough will ask:

1. Why does the confirmation ID live in code?
2. How does the agent decide when to ask a clarifying question versus act?
3. Describe one evaluation failure and what you changed to fix it.

Be prepared to explain the actual implementation, tests and trade-offs. Do not claim features or results that are not present in the repository and verified.

## Submission Requirements Captured from the Submission Form

The submission screen shown in the project conversation adds these requirements/checks:

- Submission closes **Sunday, 27 December 2026 at 11:59 PM IST**; links lock once submitted.
- GitHub repository URL is required. The repository must be public and created after **21 December 2026, 12:00 AM**.
- The form asks for commits across five days.
- A live link to the working solution is required. It must work without the developer present and remain available until **31 January** (the form gives no year; 2027 is inferred).
- Before submission, verify the live link in an incognito window.
- No secrets in the repository or its history.
- `README.md` must cover setup, `.env.example`, test logins, feature status and an AI usage log.
- `README.md` must explain how to obtain a test token via `POST /api/eval/token` and use it as the MCP bearer token (original brief).
- `ARCHITECTURE.md` must include a diagram, data model and trade-offs.
- Required endpoints and MCP tool names must remain exact.
- A three-line description of what was built, how it was built and what comes next is required, with a 600-character maximum.
- The form includes a declaration that the repository is public, contains README and ARCHITECTURE documentation, and that the submitter built the project and understands every line. Only make this declaration if it is accurate.

Treat the submission-form requirements as additional delivery constraints; they do not replace the mandatory technical contract above.
