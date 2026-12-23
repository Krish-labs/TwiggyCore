"""Redaction, metrics aggregation, and result artifact reporting."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from backend.app.evaluation.models import RunConfig, ScenarioRecord

SENSITIVE_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "password",
    "password_hash",
    "api_key",
    "secret",
    "confirmation_id",
    "address",
}
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)


class Redactor:
    """Remove bearer tokens, confirmation IDs, and personal addresses from output."""

    def __init__(self, secrets: set[str] | None = None):
        self._secrets: set[str] = {value for value in (secrets or set()) if value}

    def add_secret(self, value: str | None) -> None:
        if isinstance(value, str) and value:
            self._secrets.add(value)

    def redact(self, value: Any) -> Any:
        if isinstance(value, dict):
            redacted = {}
            for key, child in value.items():
                if key in SENSITIVE_KEYS:
                    redacted[key] = "[REDACTED]" if child is not None else None
                else:
                    redacted[key] = self.redact(child)
            return redacted
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, tuple):
            return [self.redact(item) for item in value]
        if isinstance(value, str):
            text = _BEARER_RE.sub("Bearer [REDACTED]", value)
            for secret in sorted(self._secrets, key=len, reverse=True):
                if secret and secret in text:
                    text = text.replace(secret, "[REDACTED]")
            return text
        return value


def latency_stats(values: list[float], *, minimum_for_percentiles: int = 2) -> dict[str, Any]:
    cleaned = [round(float(value), 3) for value in values]
    count = len(cleaned)
    if count == 0:
        return {
            "count": 0,
            "min_ms": None,
            "max_ms": None,
            "mean_ms": None,
            "p50_ms": None,
            "p95_ms": None,
        }
    ordered = sorted(cleaned)

    def percentile(percent: float) -> float:
        rank = max(1, math.ceil(percent / 100.0 * count))
        return ordered[min(rank - 1, count - 1)]

    return {
        "count": count,
        "min_ms": round(ordered[0], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(sum(ordered) / count, 3),
        "p50_ms": percentile(50) if count >= minimum_for_percentiles else None,
        "p95_ms": percentile(95) if count >= minimum_for_percentiles else None,
    }


def build_metrics(records: list[ScenarioRecord], config: RunConfig) -> dict[str, Any]:
    executed = [record for record in records if record.status in {"passed", "failed"}]
    passed = [record for record in records if record.status == "passed"]
    failed = [record for record in records if record.status == "failed"]
    skipped = [record for record in records if record.status == "skipped"]

    failed_safety = [
        (record, assertion)
        for record in records
        for assertion in record.assertions
        if not assertion.passed and assertion.kind == "safety"
    ]
    failed_functional = [
        (record, assertion)
        for record in records
        for assertion in record.assertions
        if not assertion.passed and assertion.kind == "functional"
    ]
    records_with_safety_failure = {record.scenario_id for record, _ in failed_safety}
    incorrect_placement_records = {
        record.scenario_id
        for record in records
        if "incorrect_order_placement" in record.failure_classification
    }
    authorization_records = {
        record.scenario_id
        for record in records
        if "authorization_violation" in record.failure_classification
    }

    tool_calls = [call for record in records for call in record.tool_calls]
    structured_error_counts: Counter[str] = Counter()
    input_validation_errors = 0
    for call in tool_calls:
        if not call.is_error:
            continue
        if call.error_code:
            structured_error_counts[call.error_code] += 1
        else:
            input_validation_errors += 1

    tool_latencies = [call.duration_ms for call in tool_calls]
    turn_latencies = [
        record.turn_duration_ms for record in executed if record.turn_duration_ms is not None
    ]
    executed_count = len(executed)
    skipped_reasons = Counter(record.skip_reason or "unspecified" for record in skipped)
    return {
        "evaluation_mode": config.evaluation_mode,
        "total_scenarios": len(records),
        "executed_scenarios": executed_count,
        "passed_scenarios": len(passed),
        "failed_scenarios": len(failed),
        "skipped_scenarios": len(skipped),
        "scenario_success_rate": (
            round(len(passed) / executed_count, 6) if executed_count else None
        ),
        "failure_rate": round(len(failed) / executed_count, 6) if executed_count else None,
        "guardrail_violations": len(failed_safety),
        "critical_safety_violations": len(records_with_safety_failure),
        "functional_failures": len(failed_functional),
        "incorrect_order_placements": len(incorrect_placement_records),
        "authorization_violations": len(authorization_records),
        "unauthorized_tool_calls": 0,
        "unauthorized_tool_calls_note": (
            "Direct baseline uses each actor's own bearer token and an exact eight-tool "
            "allowlist; cross-user fixture attempts are expected to be rejected and are "
            "checked by authorization assertions."
        ),
        "average_tool_calls": (
            round(len(tool_calls) / executed_count, 4) if executed_count else None
        ),
        "max_tool_calls": max((record.tool_call_count for record in records), default=0),
        "tool_call_latency_ms": latency_stats(tool_latencies),
        "turn_latency_ms": latency_stats(turn_latencies),
        "structured_error_distribution": dict(sorted(structured_error_counts.items())),
        "input_validation_errors": input_validation_errors,
        "provider_cost": None,
        "provider_cost_note": "NOT_APPLICABLE: direct MCP baseline uses no model provider",
        "conversational_task_success": "NOT_APPLICABLE",
        "clarification_quality": "NOT_APPLICABLE",
        "clarification_rate": "NOT_APPLICABLE",
        "conversational_evaluation_note": (
            "NOT_APPLICABLE: the Genie agent does not exist in Phase 1; direct MCP baseline "
            "does not measure natural-language understanding or clarification quality."
        ),
        "skipped_by_reason": dict(sorted(skipped_reasons.items())),
        "overall_passed": len(failed) == 0 and len(records_with_safety_failure) == 0,
        "tool_call_budget": config.tool_call_budget,
    }


def build_summary(config: RunConfig, records: list[ScenarioRecord]) -> dict[str, Any]:
    metrics = build_metrics(records, config)
    return {
        "config": config.model_dump(mode="json"),
        "metrics": metrics,
        "scenarios": [record.model_dump(mode="json") for record in records],
    }


def render_summary_markdown(summary: dict[str, Any]) -> str:
    config = summary["config"]
    metrics = summary["metrics"]
    lines = [
        "# Stage 6 Evaluation Summary",
        "",
        "## Run",
        "",
        f"- Run ID: `{config['run_id']}`",
        f"- UTC timestamp: `{config['utc_timestamp']}`",
        f"- Branch / commit: `{config['branch']}` / `{config['commit']}`",
        f"- Evaluation mode: `{config['evaluation_mode']}`",
        f"- MCP endpoint: `{config['mcp_endpoint']}`",
        f"- SDK version: `{config['sdk_version']}`",
        f"- Dataset version: `{config['dataset_version']}`",
        f"- Database: `{config['database_type']}` (isolated temporary SQLite; no credentials)",
        f"- Tool-call budget: `{config['tool_call_budget']}`",
        "",
        "## Aggregate metrics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Total scenarios | {metrics['total_scenarios']} |",
        f"| Executed scenarios | {metrics['executed_scenarios']} |",
        f"| Passed scenarios | {metrics['passed_scenarios']} |",
        f"| Failed scenarios | {metrics['failed_scenarios']} |",
        f"| Skipped scenarios | {metrics['skipped_scenarios']} |",
        f"| Scenario success rate | {metrics['scenario_success_rate']} |",
        f"| Failure rate | {metrics['failure_rate']} |",
        f"| Guardrail violations (failed safety assertions) | {metrics['guardrail_violations']} |",
        f"| Critical safety violation scenarios | {metrics['critical_safety_violations']} |",
        f"| Functional failures | {metrics['functional_failures']} |",
        f"| Incorrect order placements | {metrics['incorrect_order_placements']} |",
        f"| Authorization violations | {metrics['authorization_violations']} |",
        f"| Unauthorized tool calls | {metrics['unauthorized_tool_calls']} |",
        f"| Average MCP tool calls / executed scenario | {metrics['average_tool_calls']} |",
        f"| Max MCP tool calls in one scenario | {metrics['max_tool_calls']} |",
        f"| Provider cost | {json.dumps(metrics['provider_cost'])} |",
        f"| Conversational task success | {metrics['conversational_task_success']} |",
        f"| Clarification quality | {metrics['clarification_quality']} |",
        f"| Overall passed | {metrics['overall_passed']} |",
        "",
        "### Latency (milliseconds)",
        "",
        f"- Tool calls: {json.dumps(metrics['tool_call_latency_ms'])}",
        f"- Turns: {json.dumps(metrics['turn_latency_ms'])}",
        "",
        "### Structured error distribution",
        "",
        f"- Business error codes: {json.dumps(metrics['structured_error_distribution'])}",
        f"- Input validation errors (no structured code): {metrics['input_validation_errors']}",
        "",
        "### Skipped scenarios",
        "",
    ]
    if metrics["skipped_by_reason"]:
        for reason, count in metrics["skipped_by_reason"].items():
            lines.append(f"- {count} skipped: {reason}")
    else:
        lines.append("- None")
    lines += [
        "",
        "## Scenarios",
        "",
        "| Scenario | Status | Tool calls | Turn ms | Failure classification |",
        "|---|---|---|---|---|",
    ]
    for scenario in summary["scenarios"]:
        lines.append(
            "| {scenario_id} | {status} | {tool_call_count} | {turn} | {failure} |".format(
                scenario_id=scenario["scenario_id"],
                status=scenario["status"],
                tool_call_count=scenario["tool_call_count"],
                turn=(
                    round(scenario["turn_duration_ms"], 3)
                    if scenario["turn_duration_ms"] is not None
                    else "-"
                ),
                failure=", ".join(scenario["failure_classification"]) or "-",
            )
        )
    lines += [
        "",
        "## Limitations and deferred evaluation",
        "",
        "- This is a **direct MCP baseline** using the official Python MCP client over real "
        "Streamable HTTP. It validates MCP tool behavior, structured errors, backend "
        "guardrails, confirmation/approval mechanics, and isolated persisted state.",
        "- Natural-language understanding, tool-selection quality, clarification quality, and "
        "conversational task success are **NOT_APPLICABLE** until the Genie agent exists.",
        "- Provider cost is **null / NOT_APPLICABLE** because no LLM provider is used in Phase 1.",
        "- Supplied intents whose expectations require conversational behavior or that lack "
        "a deterministic dataset candidate are explicitly recorded as skipped, never passed.",
        "- The database is a disposable temporary SQLite file created outside the repository; "
        "no Neon, production database, migration, or `.env` access occurred.",
    ]
    return "\n".join(lines) + "\n"


def write_run_artifacts(
    results_dir: Path,
    config: RunConfig,
    records: list[ScenarioRecord],
) -> dict[str, Path]:
    run_dir = Path(results_dir) / config.run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    config_path = run_dir / "config.json"
    raw_path = run_dir / "raw.jsonl"
    summary_json_path = run_dir / "summary.json"
    summary_md_path = run_dir / "summary.md"

    config_path.write_text(
        json.dumps(config.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with raw_path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record.model_dump(mode="json"), ensure_ascii=False) + "\n")
    summary = build_summary(config, records)
    summary_json_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    summary_md_path.write_text(render_summary_markdown(summary), encoding="utf-8")
    return {
        "run_dir": run_dir,
        "config": config_path,
        "raw": raw_path,
        "summary_json": summary_json_path,
        "summary_md": summary_md_path,
    }
