# Evaluation results

This directory is managed by `backend/scripts/eval_mcp_baseline.py`. It records two
different kinds of evidence; do not treat them as interchangeable.

| Mode | Command flag | Model | What it measures | Provider cost |
|---|---|---|---|---|
| Direct MCP baseline | default / `--mode direct_mcp_baseline` | none | Deterministic plans executed through the real Stage 5 `/mcp` Streamable HTTP endpoint with the official Python `mcp.Client` | `null` |
| Scripted conversational Genie | `--mode conversational_genie` | `scripted/deterministic-mock` | Genie policy, persistence, approval boundaries and real local MCP integration with fixture model turns | `null` |
| Real-LLM conversational | — | — | **Not implemented and not run.** No live-provider task success, clarification-quality or cost figures exist. | n/a |

## Running the deterministic evaluations

Run from the repository root with the virtual environment prepared:

```bash
# Direct MCP baseline: 40 supplied intent plans + 15 deterministic fixtures
.venv/bin/python backend/scripts/eval_mcp_baseline.py

# Run selected scenarios only
.venv/bin/python backend/scripts/eval_mcp_baseline.py --scenario S07_explicit_approval

# Scripted deterministic conversational Genie mode (no paid model calls)
.venv/bin/python backend/scripts/eval_mcp_baseline.py --mode conversational_genie
```

Both deterministic modes use a disposable temporary SQLite database outside the
repository, seed the supplied dataset, call the existing `/api/eval/token` flow, and
never use `.env` credentials, a hosted database, migrations, or a production service.
Outputs redact bearer tokens, confirmation IDs, addresses and Authorization headers.

## Result artifacts

Each run writes a unique directory under `evals/results/`:

```text
evals/results/<run_id>/
  config.json    # run metadata, branch/commit, dataset hash, endpoint without credentials
  raw.jsonl      # one sanitized record per scenario (direct mode)
  summary.json   # aggregate metrics and per-scenario results (direct mode)
  summary.md     # human-readable summary (direct mode)
```

Conversational runs write:

```text
evals/results/<run_id>-conversational/
  conversational.json
  conversational.md
```

Generated run directories are ignored by Git; only this README and `.gitkeep` are
tracked. To retain a run as review evidence, copy its redacted summary/config files
deliberately after checking them for secrets; do not commit the whole results tree by
default.

## Recorded results and limits

- **Direct MCP baseline:** 55 scenarios total, 46 executed (31 of 40 supplied intents +
  15 fixtures), 46 passed, 0 failed, 0 safety violations, 9 supplied intents explicitly
  skipped with reasons; average 4.087 MCP tool calls per executed scenario; provider
  cost `null`. This is the historical baseline, not a current live-service run.
- **Scripted conversational mode:** eleven scenarios (closed restaurant, unavailable
  dish, empty cart, invalid quantity, restaurant switching, prompt-injection catalog,
  allergen/diet/budget rejections, unapproved placement attempt, one clarification) run
  through the Genie turn service and real local MCP transport. It measures deterministic
  policy and integration, not natural-language model quality; provider/model is
  `scripted/deterministic-mock` and cost is `null`.
- **Not measured:** real-LLM understanding, clarification quality, tool-selection
  quality, live provider latency/cost, deployed `/mcp` behavior, or browser approval
  flows. See [`docs/RELEASE_CHECKLIST.md`](../../docs/RELEASE_CHECKLIST.md) for the
  current prerequisites.
