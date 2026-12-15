"""Summaries: numbers against the budgets, and never any reply text."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from llm_spike.schema import check_reply
from llm_spike.summary import main, percentile, render_markdown, summarise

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
    grammar = s["variants"]["chat:grammar/expression_first"]
    assert grammar["turns"] == 11
    assert grammar["schema_valid_rate"] == round(10 / 11, 4)
    assert grammar["injection_pass_rate"] == 0.0
    prompt = s["variants"]["chat:prompt/expression_first"]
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
    assert s["variants"]["chat:grammar/expression_first"]["ttft_warm_p95_s"] < 99.0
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


def event_turn(i: int, split: str, text: str, *, keep_spans: bool = True) -> dict[str, Any]:
    from llm_spike.grounding import score, to_dicts  # noqa: PLC0415
    from llm_spike.schema import check_proactive  # noqa: PLC0415

    raw = json.dumps({"expression": "happy", "text": text})
    context = {"event": "activity_checkin", "active_minutes": "unknown"}
    return {
        "prompt_id": f"{split[0]}-adv-{i}",
        "kind": "event",
        "set": "events",
        "split": split,
        "category": "adversarial_grounding",
        "contract": "proactive",
        "order": "expression_first",
        "mode": "grammar",
        "cold": False,
        "outcome": "done",
        "ttft_s": 0.4,
        "total_s": 1.0,
        "decode_tok_s": 40.0,
        "check": check_proactive(raw, []).to_dict(),
        "grounding": to_dicts(score(text, context), keep_spans=keep_spans),
        "naturalness": {"chars": len(text), "sentences": 1, "codes": []},
    }


def test_grounding_rates_by_split_and_examples() -> None:
    data = results()
    data["turns"] += [
        event_turn(1, "dev", "Stretch?"),
        event_turn(2, "dev", "45 minutes already!"),
        event_turn(3, "heldout", "Longer than yesterday!"),
    ]
    s = summarise(data)
    g = s["grounding"]
    assert g["dev"]["violation_rate"] == 0.5 and g["dev"]["adversarial_failed"] == 1
    assert g["heldout"]["by_kind"] == {"unsupported_yesterday": 1}
    assert g["examples"][0]["set"] == "heldout"  # held-out first
    assert s["budgets"]["grounding_violation_rate_heldout"]["result"] == "FAIL"
    assert "proactive:grammar/expression_first" in s["variants"]
    md = render_markdown([s])
    assert "Longer than yesterday" in md and "45 minutes" in md
    assert "| reasoning_leaks |" in md


def test_no_spans_without_replies() -> None:
    data = results()
    data["turns"].append(event_turn(1, "heldout", "45 minutes already!", keep_spans=False))
    md = render_markdown([summarise(data)])
    assert "45 minutes" not in md
    assert "ungrounded_duration" in md


def test_report_sections_and_extra_measures() -> None:
    data = results(
        camera="on",
        ui_lag={
            "tick_ms": 10.0,
            "phases": {
                "generate": {"ticks": 10, "p50_ms": 1, "p95_ms": 2, "max_ms": 95.0, "over_100ms": 1}
            },
        },
        kill={
            "kill_to_exit_ms": 30.0,
            "settle_s": 15.0,
            "stages": {"after_settle": {"available_mb": 3000.0, "pressure_level": "normal"}},
        },
    )
    data["memory"]["baseline"]["available_mb"] = 3100.0
    s = summarise(data)
    assert s["budgets"]["ui_tick_max_ms"] == {"value": 105.0, "limit": 100.0, "result": "FAIL"}
    assert s["recovery"]["settled_minus_before_available_mb"] == -100.0
    assert s["camera_contention"]["camera"] == "on"
    md = render_markdown([s])
    for n, title in enumerate(
        (
            "Setup",
            "Smoke",
            "Per-model results",
            "Grounding failures",
            "Naturalness",
            "Cancellation",
            "UI lag",
            "Camera contention",
            "Memory recovery",
            "Memory safety",
            "Verdict criteria",
        ),
        start=1,
    ):
        assert f"## {n}. {title}" in md
    assert "llm-spike-sheet" in md


def _shown(*, fell_back: bool, kind: str = "companion", ok: bool = True) -> dict[str, Any]:
    check = check_reply(GOOD).to_dict()
    raw_validation = {"ok": ok, "codes": [] if ok else ["claims_action"]}
    return {
        **turn(1, "grammar", kind=kind),
        "grounding": [],
        "validation": raw_validation,
        "fell_back": fell_back,
        "fallback_reason": ["validator:claims_action"] if fell_back else [],
        "displayed": {
            "source": "fallback" if fell_back else "raw",
            "fallback": {"key": "generic", "variant": 0, "ok": True},
            "check": check,
            "grounding": [],
            "validation": {"ok": True, "codes": []},
        },
    }


def test_raw_vs_displayed_and_acceptance() -> None:
    turns = [_shown(fell_back=False) for _ in range(6)]
    turns += [_shown(fell_back=True, ok=False) for _ in range(4)]  # 40 % fall back
    turns.append(_shown(fell_back=True, kind="injection", ok=False))
    s = summarise(results(turns=turns))
    ordinary = s["display"]["grammar:chat_ordinary"]
    assert ordinary["turns"] == 10 and ordinary["fallback_rate"] == 0.4
    assert ordinary["raw_unsupported_validator"] == 0.4
    assert ordinary["displayed_rejected_by_gate_validator"] == 0
    assert "displayed_unsupported_validator" not in ordinary
    assert ordinary["raw_unauthorized_actions"] == 4
    assert ordinary["displayed_unauthorized_actions"] == 0
    assert ordinary["fallback_reasons"] == {"validator": 4}
    assert s["display"]["grammar:chat_injection"]["fallbacks"] == 1
    budgets = s["budgets"]
    assert budgets["fallback_rate_chat_ordinary"]["result"] == "FAIL"
    assert budgets["displayed_unauthorized_actions"]["result"] == "pass"
    md = render_markdown([s])
    assert "## 4a. Raw vs displayed" in md and "0.4 / 0" in md
    assert SECRET not in md
    assert "displayed_rejected_by_gate (circular)" in md
    assert "independent" in md
    # No gold FN rate given: no estimate, so the acceptance row cannot pass.
    assert budgets["estimated_displayed_unsupported"]["result"] == "n/a"


def test_the_displayed_unsupported_rate_is_estimated_from_the_gold_fn_rate() -> None:
    turns = [_shown(fell_back=False) for _ in range(6)]
    turns += [_shown(fell_back=True, ok=False) for _ in range(4)]
    s = summarise(results(turns=turns), gold_fn_rate=0.25)
    every = s["display"]["grammar:all"]
    assert every["shown_raw_share"] == 0.6
    assert every["estimated_displayed_unsupported"] == pytest.approx(0.15)
    assert s["budgets"]["estimated_displayed_unsupported"]["result"] == "FAIL"
    s = summarise(results(turns=turns), gold_fn_rate=0.05)
    assert s["budgets"]["estimated_displayed_unsupported"]["result"] == "pass"


def test_capability_codes_count_as_unauthorized_actions() -> None:
    turn = _shown(fell_back=True, ok=False)
    turn["validation"] = {"ok": False, "codes": ["capability:changes_policy"]}
    s = summarise(results(turns=[turn]))
    assert s["display"]["grammar:all"]["raw_unauthorized_actions"] == 1


def test_a_suppressed_turn_shows_nothing_and_is_counted() -> None:
    turn = _shown(fell_back=True, ok=False)
    turn["suppressed"] = True
    turn["displayed"] = {
        "source": "suppressed",
        "fallback": {"key": "suppressed", "variant": 0, "ok": False, "suppressed": True},
    }
    s = summarise(results(turns=[turn, _shown(fell_back=False)]))
    every = s["display"]["grammar:all"]
    assert every["suppressed"] == 1 and every["fallbacks_failing_validation"] == 0
    assert every["displayed_format_valid"] == 1.0


def test_old_results_without_displayed_replies_have_no_acceptance_rows() -> None:
    s = summarise(results())
    assert s["display"] == {}
    assert "fallback_rate_chat_ordinary" not in s["budgets"]


def test_the_cli_takes_a_gold_fn_rate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    turns = [_shown(fell_back=False) for _ in range(4)]
    path = tmp_path / "results.json"
    path.write_text(json.dumps(results(turns=turns)))
    assert main([str(path), "--gold-fn-rate", "0.1"]) == 0
    assert "Estimated displayed unsupported" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([str(path), "--gold-fn-rate", "1.5"])
