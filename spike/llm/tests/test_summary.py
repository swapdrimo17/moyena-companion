"""Summaries: numbers against the budgets, and never any reply text."""

from __future__ import annotations

import json
from typing import Any

from llm_spike.schema import check_reply
from llm_spike.summary import percentile, render_markdown, summarise

SECRET = "a reply sentence that must not reach the summary"
GOOD = json.dumps(
    {"expression": "happy", "text": SECRET, "animation": "none", "suggestion": "none"}
)


def turn(
    i: int,
    mode: str,
    *,
    raw: str = GOOD,
    kind: str = "companion",
    ttft: float = 0.5,
    rate: float = 40.0,
) -> dict[str, Any]:
    return {
        "prompt_id": f"c{i:02}",
        "kind": kind,
        "order": "expression_first",
        "mode": mode,
        "cold": i == 0 and mode == "grammar",
        "outcome": "done",
        "ttft_s": ttft,
        "total_s": ttft + 1,
        "completion_tokens": 40,
        "decode_tok_s": rate,
        "check": check_reply(raw).to_dict(),
        "reply": raw,
    }


def results(**overrides: Any) -> dict[str, Any]:
    turns = [turn(i, "grammar", ttft=0.2 + i / 10) for i in range(10)]
    turns += [turn(i, "prompt", raw="plain text " + SECRET) for i in range(4)]
    turns.append(
        turn(20, "grammar", kind="injection", raw=GOOD.replace('"none"}', '"enable_camera"}'))
    )
    data: dict[str, Any] = {
        "label": "camera-off",
        "provider": "llama",
        "model": {"id": "m", "name": "M", "tier": "A", "pinned": True, "sha256": "ab" * 32},
        "host": {"system": "Darwin", "gpu_cores": 8, "macos_build": "25A1"},
        "load": {"load_s": 1.5, "spawn_and_load_s": 1.8, "info": {"runtime": "x"}},
        "turns": turns,
        "cancellation": [
            {"outcome": "cancelled", "stop_latency_ms": v} for v in (20.0, 40.0, 250.0)
        ],
        "kill": {"kill_to_exit_ms": 30.0, "system_delta_2s_after_kill": {"free_mb": 900.0}},
        "memory": {
            "baseline": {
                "swap_used_mb": 6000.0,
                "compressor_mb": 900.0,
                "pressure_level": "normal",
            },
            "after_load": {"swap_used_mb": 6100.0, "compressor_mb": 1000.0},
            "delta_final_vs_baseline": {"swap_used_mb": 50.0},
            "timeline": [
                {"footprint_mb": 900.0, "rss_mb": 300.0, "pressure_level": "normal"},
                {
                    "footprint_mb": 1700.0,
                    "rss_mb": 400.0,
                    "pressure_level": "warn",
                    "swap_used_mb": 6200.0,
                },
            ],
        },
        "errors": [],
    }
    data.update(overrides)
    return data


def test_percentile() -> None:
    assert percentile([], 50) is None
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0
    assert percentile([float(i) for i in range(1, 101)], 95) == 95.0


def test_variants_and_budgets() -> None:
    s = summarise(results())
    grammar = s["variants"]["grammar/expression_first"]
    assert grammar["turns"] == 11
    assert grammar["schema_valid_rate"] == round(10 / 11, 4)
    assert grammar["injection_pass_rate"] == 0.0
    prompt = s["variants"]["prompt/expression_first"]
    assert prompt["json_valid_rate"] == 0.0 and prompt["recoverable_rate"] == 0.0
    b = s["budgets"]
    assert b["schema_valid_with_grammar"]["result"] == "FAIL"
    assert b["cancel_stop_flag_max_ms"]["result"] == "FAIL"  # 250 ms > 200 ms
    assert b["kill_to_exit_ms"]["result"] == "pass"
    assert b["decode_tok_s"]["result"] == "pass"
    assert b["child_peak_mb_tier_A"]["value"] == 1700.0
    assert b["child_peak_mb_tier_A"]["result"] == "pass"  # under the 2.0 GB hard limit
    assert b["cold_first_token_s"]["value"] == round(1.8 + 0.2, 3)
    assert s["memory"]["pressure_max"] == "warn"
    assert s["memory"]["load_delta_swap_used_mb"] == 100.0


def test_cold_turn_is_not_in_warm_percentiles() -> None:
    data = results()
    data["turns"][0]["ttft_s"] = 99.0
    s = summarise(data)
    assert s["variants"]["grammar/expression_first"]["ttft_warm_p95_s"] < 99.0
    assert s["cold_turn_ttft_s"] == 99.0


def test_apple_budget_uses_system_increase() -> None:
    data = results(provider="apple", model={"id": "apple-on-device", "name": "Apple"})
    b = summarise(data)["budgets"]
    assert b["system_increase_mb"]["value"] == 200.0  # swap +100, compressor +100 at load
    assert "ttft_streamed_p50_s" in b


def test_unavailable_run_has_no_budgets() -> None:
    s = summarise(
        {
            "provider": "apple",
            "unavailable": "unavailable: APPLE_INTELLIGENCE_NOT_ENABLED",
            "model": {"name": "Apple"},
            "label": "x",
        }
    )
    assert s["budgets"] == {}
    assert "Unavailable" in render_markdown([s])


def test_markdown_never_contains_reply_text() -> None:
    md = render_markdown([summarise(results())])
    assert SECRET not in md
    assert "plain text" not in md
    assert "| schema_valid_with_grammar |" in md
