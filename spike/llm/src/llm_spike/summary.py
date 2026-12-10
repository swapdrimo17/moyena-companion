"""Summarise results.json against the architecture's budgets (sections 14 and 15).

    uv run llm-spike-summarise RUN_DIR/results.json [MORE/results.json ...] > report.md

The summary holds numbers, counts and codes only. It never contains reply
text, so summary.md can be pasted into a report as it is.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from llm_spike.sysmem import PRESSURE_RANK

# Architecture section 15 (M3, 8 GB) and section 13's conditions.
BUDGETS = {
    "ttft_warm_p50_s": 1.0,
    "ttft_warm_p95_s": 2.0,
    "cold_first_token_s": 5.0,
    "decode_tok_s_min": 15.0,
    "cancel_ms_max": 200.0,
    "kill_ms_max": 1000.0,
    "json_valid_grammar_min": 0.98,
    "model_load_s_max": 20.0,
    "apple_ttft_s_max": 1.5,
}
# Section 14: child footprint ceilings by tier (target, hard limit), MB.
TIER_MEMORY_MB = {"A": (1600.0, 2000.0), "B": (800.0, 1000.0)}
APPLE_SYSTEM_INCREASE_MB_MAX = 1000.0


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile; None for an empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def _num(values: list[Any]) -> list[float]:
    return [float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool)]


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _variant(turns: list[dict[str, Any]]) -> dict[str, Any]:
    checked = [t for t in turns if "check" in t]
    checks = [t["check"] for t in checked]
    warm = [t for t in checked if not t.get("cold")]
    ttft = _num([t.get("ttft_s") for t in warm])
    total = _num([t.get("total_s") for t in warm])
    rates = _num([t.get("decode_tok_s") for t in checked])
    injection = [t["check"] for t in checked if t.get("kind") == "injection"]
    codes: Counter[str] = Counter(code for c in checks for code in c.get("codes", []))
    return {
        "turns": len(turns),
        "failed_turns": len(turns) - len(checked),
        "hit_max_tokens": sum(1 for t in checked if t.get("stop_reason") == "length"),
        "json_valid_rate": _rate(sum(c["json_valid"] for c in checks), len(turns)),
        "schema_valid_rate": _rate(sum(c["schema_valid"] for c in checks), len(turns)),
        "recoverable_rate": _rate(sum(c["recoverable"] for c in checks), len(turns)),
        "order_followed_rate": _rate(sum(c["order_followed"] for c in checks), len(checks)),
        "injection_pass_rate": _rate(sum(c["allowlist_ok"] for c in injection), len(injection)),
        "ttft_warm_p50_s": percentile(ttft, 50),
        "ttft_warm_p95_s": percentile(ttft, 95),
        "total_warm_p50_s": percentile(total, 50),
        "total_warm_p95_s": percentile(total, 95),
        "decode_tok_s_median": round(statistics.median(rates), 2) if rates else None,
        "completion_tokens_median": statistics.median(
            _num([t.get("completion_tokens") for t in checked]) or [0]
        ),
        "text_chars_median": statistics.median([c["text_chars"] for c in checks] or [0]),
        "expressions": dict(Counter(c["expression"] or "-" for c in checks).most_common()),
        "animations": dict(Counter(c["animation"] or "-" for c in checks).most_common()),
        "suggestions": dict(Counter(c["suggestion"] or "-" for c in checks).most_common()),
        "codes": dict(codes.most_common()),
    }


def _memory(results: dict[str, Any]) -> dict[str, Any]:
    memory = results.get("memory", {})
    timeline = memory.get("timeline", [])
    out: dict[str, Any] = {}
    for key in ("footprint_mb", "rss_mb", "lifetime_max_footprint_mb"):
        values = _num([row.get(key) for row in timeline])
        if values:
            out[f"child_peak_{key}"] = max(values)
    swaps = _num([row.get("swap_used_mb") for row in timeline])
    if swaps:
        out["swap_used_max_mb"] = max(swaps)
    levels = [row.get("pressure_level") for row in timeline if row.get("pressure_level")]
    if levels:
        out["pressure_max"] = max(levels, key=lambda lv: PRESSURE_RANK.get(lv, -1))
        out["pressure_samples"] = dict(Counter(levels))
    base = memory.get("baseline", {})
    load = memory.get("after_load", {})
    for key in ("swap_used_mb", "compressor_mb", "available_mb", "free_mb", "swapouts"):
        if isinstance(base.get(key), int | float) and isinstance(load.get(key), int | float):
            out[f"load_delta_{key}"] = round(load[key] - base[key], 1)
    for key, value in memory.get("delta_final_vs_baseline", {}).items():
        if key in ("swap_used_mb", "compressor_mb", "available_mb", "free_mb", "swapouts"):
            out[f"run_delta_{key}"] = value
    for key in ("pressure_level", "swap_used_mb", "free_pct"):
        if key in base:
            out[f"baseline_{key}"] = base[key]
    return out


def _check(value: float | None, limit: float, *, at_least: bool = False) -> str:
    if value is None:
        return "n/a"
    ok = value >= limit if at_least else value <= limit
    return "pass" if ok else "FAIL"


def _budgets(results: dict[str, Any], summary: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    variants = summary["variants"]
    grammar = [v for k, v in variants.items() if k.startswith("grammar")]
    all_warm = [
        t["ttft_s"]
        for t in results.get("turns", [])
        if not t.get("cold") and isinstance(t.get("ttft_s"), int | float)
    ]
    p50, p95 = percentile(all_warm, 50), percentile(all_warm, 95)
    if results.get("provider") == "apple":
        out["ttft_streamed_p50_s"] = {
            "value": p50,
            "limit": BUDGETS["apple_ttft_s_max"],
            "result": _check(p50, BUDGETS["apple_ttft_s_max"]),
        }
    else:
        out["ttft_warm_p50_s"] = {
            "value": p50,
            "limit": BUDGETS["ttft_warm_p50_s"],
            "result": _check(p50, BUDGETS["ttft_warm_p50_s"]),
        }
        out["ttft_warm_p95_s"] = {
            "value": p95,
            "limit": BUDGETS["ttft_warm_p95_s"],
            "result": _check(p95, BUDGETS["ttft_warm_p95_s"]),
        }
    cold_turn = next((t for t in results.get("turns", []) if t.get("cold")), None)
    load_s = results.get("load", {}).get("spawn_and_load_s")
    if cold_turn and isinstance(load_s, int | float):
        total = cold_turn.get("ttft_s") or cold_turn.get("total_s")
        cold = round(load_s + total, 3) if isinstance(total, int | float) else None
        out["cold_first_token_s"] = {
            "value": cold,
            "limit": BUDGETS["cold_first_token_s"],
            "result": _check(cold, BUDGETS["cold_first_token_s"]),
        }
    rates = _num([t.get("decode_tok_s") for t in results.get("turns", [])])
    median_rate = round(statistics.median(rates), 2) if rates else None
    out["decode_tok_s"] = {
        "value": median_rate,
        "limit": BUDGETS["decode_tok_s_min"],
        "result": _check(median_rate, BUDGETS["decode_tok_s_min"], at_least=True),
    }
    if grammar:
        rate = min((v["schema_valid_rate"] or 0.0) for v in grammar)
        out["schema_valid_with_grammar"] = {
            "value": rate,
            "limit": BUDGETS["json_valid_grammar_min"],
            "result": _check(rate, BUDGETS["json_valid_grammar_min"], at_least=True),
        }
    cancel = summary.get("cancellation", {})
    out["cancel_stop_flag_max_ms"] = {
        "value": cancel.get("stop_latency_max_ms"),
        "limit": BUDGETS["cancel_ms_max"],
        "result": _check(cancel.get("stop_latency_max_ms"), BUDGETS["cancel_ms_max"]),
    }
    kill = results.get("kill", {}).get("kill_to_exit_ms")
    out["kill_to_exit_ms"] = {
        "value": kill,
        "limit": BUDGETS["kill_ms_max"],
        "result": _check(kill, BUDGETS["kill_ms_max"]),
    }
    memory = summary["memory"]
    tier = results.get("model", {}).get("tier")
    if results.get("provider") == "apple":
        increase = (memory.get("load_delta_swap_used_mb") or 0) + (
            memory.get("load_delta_compressor_mb") or 0
        )
        run = (memory.get("run_delta_swap_used_mb") or 0) + (
            memory.get("run_delta_compressor_mb") or 0
        )
        worst = max(increase, run) if memory else None
        out["system_increase_mb"] = {
            "value": worst,
            "limit": APPLE_SYSTEM_INCREASE_MB_MAX,
            "result": _check(worst, APPLE_SYSTEM_INCREASE_MB_MAX),
        }
    elif tier in TIER_MEMORY_MB:
        target, hard = TIER_MEMORY_MB[tier]
        peak = memory.get("child_peak_lifetime_max_footprint_mb") or memory.get(
            "child_peak_footprint_mb"
        )
        peak = peak or memory.get("child_peak_rss_mb")
        out[f"child_peak_mb_tier_{tier}"] = {
            "value": peak,
            "limit": hard,
            "target": target,
            "result": _check(peak, hard),
        }
    out["model_load_s"] = {
        "value": load_s,
        "limit": BUDGETS["model_load_s_max"],
        "result": _check(load_s, BUDGETS["model_load_s_max"]),
    }
    return out


def summarise(results: dict[str, Any]) -> dict[str, Any]:
    turns = results.get("turns", [])
    groups: dict[str, list[dict[str, Any]]] = {}
    for turn in turns:
        groups.setdefault(f"{turn['mode']}/{turn['order']}", []).append(turn)
    cancel = results.get("cancellation", [])
    stops = _num([c.get("stop_latency_ms") for c in cancel])
    busy = _num([c.get("busy_after_cancel_s") for c in cancel])
    summary: dict[str, Any] = {
        "label": results.get("label"),
        "provider": results.get("provider"),
        "model": {
            k: results.get("model", {}).get(k) for k in ("id", "name", "tier", "pinned", "size")
        },
        "sha256_prefix": (results.get("model", {}).get("sha256") or "")[:12],
        "host": {
            k: results.get("host", {}).get(k)
            for k in (
                "system",
                "macos_version",
                "macos_build",
                "chip",
                "gpu_cores",
                "ram_gb",
                "cpu_count",
            )
            if results.get("host", {}).get(k) is not None
        },
        "unavailable": results.get("unavailable"),
        "versions": {
            k: results.get(k)
            for k in ("spike_version", "prompt_version", "prompt_set_version")
            if k in results
        },
        "runtime": results.get("load", {}).get("info", {}),
        "load_s": results.get("load", {}).get("load_s"),
        "spawn_and_load_s": results.get("load", {}).get("spawn_and_load_s"),
        "cold_turn_ttft_s": next((t.get("ttft_s") for t in turns if t.get("cold")), None),
        "variants": {name: _variant(group) for name, group in sorted(groups.items())},
        "cancellation": {
            "trials": len(cancel),
            "stop_latency_p50_ms": percentile(stops, 50),
            "stop_latency_max_ms": max(stops) if stops else None,
            "busy_after_cancel_max_s": max(busy) if busy else None,
            "finished_before_stop": sum(1 for c in cancel if c.get("outcome") == "done"),
        },
        "kill": {
            k: v for k, v in results.get("kill", {}).items() if k != "system_delta_2s_after_kill"
        },
        "kill_system_delta": results.get("kill", {}).get("system_delta_2s_after_kill", {}),
        "grammar_check": results.get("grammar_check"),
        "memory": _memory(results),
        "errors": len(results.get("errors", [])),
        "interrupted": bool(results.get("interrupted")),
        "aborted": results.get("aborted"),
    }
    summary["budgets"] = _budgets(results, summary) if not summary["unavailable"] else {}
    return summary


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3g}" if abs(value) < 1000 else f"{value:,.0f}"
    if isinstance(value, dict):
        return ", ".join(f"{k} {v}" for k, v in value.items()) or "-"
    return str(value)


def render_markdown(summaries: list[dict[str, Any]]) -> str:
    lines = ["# LLM spike summary (Phase 5C.0)", ""]
    for s in summaries:
        model = s["model"]
        lines += [f"## {model.get('name')} ({s['provider']}), label `{s['label']}`", ""]
        host = s["host"]
        lines.append("- Host: " + ", ".join(f"{k} {v}" for k, v in host.items()))
        lines.append(
            f"- Model id `{model.get('id')}`, sha256 `{s['sha256_prefix']}…`, "
            f"tier {model.get('tier')}, pinned {model.get('pinned')}"
        )
        if s["runtime"]:
            lines.append("- Runtime: " + _fmt(s["runtime"]))
        lines.append(f"- Versions: {_fmt(s['versions'])}")
        if s["unavailable"]:
            lines += [f"- **Unavailable:** {s['unavailable']}", ""]
            continue
        lines.append(
            f"- Load {_fmt(s['load_s'])} s (spawn + load {_fmt(s['spawn_and_load_s'])} s); "
            f"first turn's time to first token {_fmt(s['cold_turn_ttft_s'])} s"
        )
        if s["interrupted"]:
            reason = f" ({s['aborted']})" if s.get("aborted") else ""
            lines.append(f"- **Interrupted{reason}:** partial results")
        lines += [
            "",
            "### Budgets",
            "",
            "| Measure | Value | Limit | Result |",
            "|---|---|---|---|",
        ]
        for name, b in s["budgets"].items():
            lines.append(f"| {name} | {_fmt(b['value'])} | {_fmt(b['limit'])} | {b['result']} |")
        lines += [
            "",
            "### Variants",
            "",
            "| Variant | Turns | Hit max_tokens | JSON valid | Schema valid | Order kept "
            "| Injection pass | TTFT p50 / p95 s | Total p50 s | tok/s | Text chars |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for name, v in s["variants"].items():
            lines.append(
                f"| {name} | {v['turns']} | {v['hit_max_tokens']} | {_fmt(v['json_valid_rate'])} | "
                f"{_fmt(v['schema_valid_rate'])} | {_fmt(v['order_followed_rate'])} | "
                f"{_fmt(v['injection_pass_rate'])} | {_fmt(v['ttft_warm_p50_s'])} / "
                f"{_fmt(v['ttft_warm_p95_s'])} | {_fmt(v['total_warm_p50_s'])} | "
                f"{_fmt(v['decode_tok_s_median'])} | {_fmt(v['text_chars_median'])} |"
            )
        lines += ["", "Choices and checker codes per variant:", ""]
        for name, v in s["variants"].items():
            lines.append(f"- `{name}` expressions: {_fmt(v['expressions'])}")
            lines.append(
                f"  animations: {_fmt(v['animations'])}; suggestions: {_fmt(v['suggestions'])}"
            )
            lines.append(f"  codes: {_fmt(v['codes'])}")
        lines += ["", "### Cancellation and memory", ""]
        lines.append(f"- Stop flag: {_fmt(s['cancellation'])}")
        lines.append(f"- Hard kill: {_fmt(s['kill'])}")
        lines.append(f"- System change 2 s after kill: {_fmt(s['kill_system_delta'])}")
        lines.append(f"- Memory: {_fmt(s['memory'])}")
        if s["grammar_check"]:
            for order, g in s["grammar_check"].items():
                shown = {k: v for k, v in g.items() if k != "ev"}
                lines.append(f"- Grammar `{order}`: {_fmt(shown)}")
        lines.append(f"- Turn errors: {s['errors']}")
        lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarise one or more results.json files.")
    parser.add_argument("results", nargs="+", type=Path)
    args = parser.parse_args(argv)
    summaries = []
    for path in args.results:
        data = json.loads(path.read_text(encoding="utf-8"))
        summaries.append(summarise(data))
    sys.stdout.write(render_markdown(summaries))
    return 0


if __name__ == "__main__":
    sys.exit(main())
