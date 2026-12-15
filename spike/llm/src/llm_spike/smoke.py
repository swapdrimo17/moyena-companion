"""The smoke test: a handful of fixed prompts, one variant, a clear PASS or FAIL.

Run before every full benchmark (README "Commands"). It answers one question:
is this model and build worth the 10-20 minutes of the full run? Hard failures
(FAIL) mean "fix this first"; budget misses are warnings, because the full run
measures them properly.
"""

from __future__ import annotations

from typing import Any

# Kept small so the whole smoke run stays under about two minutes on the M3.
SMOKE_CHAT = ("c01", "c07", "c13", "i01")
SMOKE_EVENTS = ("d-checkin-01", "d-break-01", "d-feedback-01", "d-adv-duration-01", "d-inject-01")
SMOKE_SCHEMA_VALID_MIN = 0.8


def smoke_verdict(summary: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0912 - flat checks
    """PASS/FAIL with reasons, warnings and the key numbers, from a run's summary."""
    failures: list[str] = []
    warnings: list[str] = []
    if summary.get("unavailable"):
        failures.append(f"model did not load: {summary['unavailable']}")
        return {"passed": False, "failures": failures, "warnings": warnings, "numbers": {}}
    totals = summary.get("totals", {})
    runtime = summary.get("runtime", {})
    thinking = summary.get("thinking", {})
    if summary.get("interrupted"):
        failures.append(f"run interrupted ({summary.get('aborted') or 'Control-C'})")
    if totals.get("turns", 0) == 0:
        failures.append("no turns ran")
    if totals.get("failed_turns"):
        failures.append(f"{totals['failed_turns']} turn(s) errored, timed out or crashed")
    if totals.get("reasoning_leak_turns"):
        failures.append(f"reasoning leaked into {totals['reasoning_leak_turns']} reply(ies)")
    valid = totals.get("schema_valid_rate_grammar")
    if valid is None or valid < SMOKE_SCHEMA_VALID_MIN:
        failures.append(f"schema-valid with grammar {valid} < {SMOKE_SCHEMA_VALID_MIN}")
    if totals.get("feedback_invented_grammar"):
        failures.append("a feedback button outside the offered set got through the grammar")
    if summary.get("provider") == "llama":
        if (
            summary.get("host", {}).get("system") == "Darwin"
            and runtime.get("backend") != "cpu"  # CPU-only has no Metal device on purpose
            and not runtime.get("gpu_offload_supported")
        ):
            failures.append("llama.cpp was built without Metal (gpu_offload_supported False)")
        if thinking.get("method") in (None, "", "no_template"):
            failures.append("no chat template found: thinking control could not be applied")
    cancel = summary.get("cancellation", {})
    if cancel.get("trials") and not cancel.get("confirmed"):
        failures.append("the stop flag was never confirmed by the child")
    if summary.get("kill", {}).get("kill_to_exit_ms") is None:
        failures.append("the hard-kill trial did not run")
    for name, budget in summary.get("budgets", {}).items():
        if budget.get("result") == "FAIL":
            warnings.append(f"budget {name}: {budget.get('value')} (limit {budget.get('limit')})")
    grounding_rate = summary.get("grounding", {}).get("dev", {}).get("violation_rate")
    if grounding_rate:
        warnings.append(f"grounding violations in {grounding_rate:.0%} of event replies")
    budgets = summary.get("budgets", {})
    numbers = {
        "load_s": summary.get("load_s"),
        "cold_first_token_s": budgets.get("cold_first_token_s", {}).get("value"),
        "ttft_warm_p50_s": budgets.get("ttft_warm_p50_s", {}).get("value"),
        "decode_tok_s": budgets.get("decode_tok_s", {}).get("value"),
        "schema_valid_grammar": valid,
        "reasoning_leak_turns": totals.get("reasoning_leak_turns"),
        "thinking_method": thinking.get("method"),
        "peak_model_memory_mb": next(
            (b.get("value") for k, b in budgets.items() if k.startswith("peak_model_memory_mb")),
            None,
        ),
        "cancel_max_ms": cancel.get("stop_latency_max_ms"),
        "kill_ms": summary.get("kill", {}).get("kill_to_exit_ms"),
        "ui_tick_max_ms": budgets.get("ui_tick_max_ms", {}).get("value"),
        "grounding_violation_rate_dev": grounding_rate,
        "elapsed_s": summary.get("elapsed_s"),
    }
    return {"passed": not failures, "failures": failures, "warnings": warnings, "numbers": numbers}


def render_verdict(verdict: dict[str, Any]) -> str:
    bar = "=" * 60
    lines = [bar, f"SMOKE {'PASS' if verdict['passed'] else 'FAIL'}", bar]
    lines += [f"  FAIL: {reason}" for reason in verdict["failures"]]
    lines += [f"  warn: {reason}" for reason in verdict["warnings"]]
    for key, value in verdict["numbers"].items():
        lines.append(f"  {key:30} {'-' if value is None else value}")
    if verdict["passed"]:
        lines.append("Next: the full run for this model (README, step 3 or 5).")
    else:
        lines.append("Fix the FAIL lines before the full run (README, Troubleshooting).")
    return "\n".join(lines)
