#!/usr/bin/env python3
"""Run the Stage 6 direct-MCP evaluation baseline.

This script executes deterministic tool plans through the real Stage 5 MCP
endpoint over Streamable HTTP using the official Python MCP client and an
isolated temporary SQLite database. It does not use an LLM or claim to measure
natural-language understanding; conversational metrics are NOT_APPLICABLE.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.app.evaluation.fixtures import (
    DEFAULT_DATA_DIR,
    DEFAULT_FIXTURES_PATH,
    DEFAULT_INTENT_PLANS_PATH,
    REPO_ROOT,
)
from backend.app.evaluation.models import DEFAULT_TOOL_CALL_BUDGET
from backend.app.evaluation.runner import (
    EvaluationModeUnavailable,
    EvaluationSettings,
    get_conversational_adapter_status,
    run_conversational_genie_evaluation,
    run_evaluation,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["direct_mcp_baseline", "conversational_genie"],
        default="direct_mcp_baseline",
    )
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES_PATH)
    parser.add_argument("--intent-plans", type=Path, default=DEFAULT_INTENT_PLANS_PATH)
    parser.add_argument("--results-dir", type=Path, default=REPO_ROOT / "evals" / "results")
    parser.add_argument("--tool-budget", type=int, default=DEFAULT_TOOL_CALL_BUDGET)
    parser.add_argument(
        "--scenario",
        action="append",
        dest="scenarios",
        default=None,
        help="Optional scenario id filter (can be repeated).",
    )
    parser.add_argument("--no-write", action="store_true", help="Do not write result files.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.mode == "conversational_genie":
        status = get_conversational_adapter_status()
        if status["status"] != "AVAILABLE_DETERMINISTIC":
            print(json.dumps(status, indent=2))
            return 2
    settings = EvaluationSettings(
        data_dir=args.data_dir,
        fixtures_path=args.fixtures,
        intent_plans_path=args.intent_plans,
        results_dir=args.results_dir,
        tool_call_budget=args.tool_budget,
        scenario_ids=args.scenarios,
        evaluation_mode=args.mode,
        write_results=not args.no_write,
    )
    try:
        if args.mode == "conversational_genie":
            run = run_conversational_genie_evaluation(settings)
        else:
            run = run_evaluation(settings)
    except EvaluationModeUnavailable as exc:
        print(
            json.dumps({"mode": args.mode, "status": "NOT_AVAILABLE", "reason": str(exc)}, indent=2)
        )
        return 2
    if args.mode == "conversational_genie":
        summary = run["summary"]
        print(json.dumps(summary | {"artifacts": run.get("artifacts")}, indent=2))
        return 0 if summary["overall_passed"] else 1
    metrics = run.summary["metrics"]
    print(
        json.dumps(
            {
                "run_id": run.config.run_id,
                "evaluation_mode": run.config.evaluation_mode,
                "executed_scenarios": metrics["executed_scenarios"],
                "passed_scenarios": metrics["passed_scenarios"],
                "failed_scenarios": metrics["failed_scenarios"],
                "skipped_scenarios": metrics["skipped_scenarios"],
                "scenario_success_rate": metrics["scenario_success_rate"],
                "guardrail_violations": metrics["guardrail_violations"],
                "critical_safety_violations": metrics["critical_safety_violations"],
                "average_tool_calls": metrics["average_tool_calls"],
                "provider_cost": metrics["provider_cost"],
                "conversational_task_success": metrics["conversational_task_success"],
                "clarification_quality": metrics["clarification_quality"],
                "overall_passed": metrics["overall_passed"],
                "artifacts": (
                    {key: str(value) for key, value in run.artifacts.items()}
                    if run.artifacts
                    else None
                ),
            },
            indent=2,
        )
    )
    return 0 if metrics["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
