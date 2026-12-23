# Evaluation results

This directory is managed by `backend/scripts/eval_mcp_baseline.py`.

Each evaluation run writes a unique directory:

```text
evals/results/<run_id>/
  config.json    # run metadata, branch/commit, dataset hash, endpoint without credentials
  raw.jsonl      # one sanitized record per scenario
  summary.json   # aggregate metrics and per-scenario results
  summary.md     # human-readable summary
```

Run the direct MCP baseline (no LLM, no conversational agent):

```bash
.venv/bin/python backend/scripts/eval_mcp_baseline.py
```

Run only selected scenarios:

```bash
.venv/bin/python backend/scripts/eval_mcp_baseline.py --scenario S07_explicit_approval
```

The conversational Genie mode is intentionally unavailable until the BFF/agent
is implemented:

```bash
.venv/bin/python backend/scripts/eval_mcp_baseline.py --mode conversational_genie
```

Generated run directories are ignored by Git to avoid committing noisy
artifacts. Only this README and `.gitkeep` are tracked. Results contain no raw
bearer tokens, confirmation IDs, or personal addresses; they are produced
against a disposable temporary SQLite database, never Neon or production.
