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
    # No wired figures or resident GGUF in these results: the footprint alone.
    assert b["peak_model_memory_mb_tier_A"]["value"] == 1700.0
    assert b["peak_model_memory_mb_tier_A"]["result"] == "pass"  # under the 2.0 GB hard limit
    assert b["peak_model_memory_mb_tier_A"]["basis"] == "footprint"
    assert b["child_footprint_or_rss_peak_mb_tier_A"]["result"] == "comparison"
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


def _load_timeline() -> list[dict[str, Any]]:
    """5 Hz around a load on an 8 GB Mac: wired jumps, free % falls, warn then critical."""
    rows: list[dict[str, Any]] = [
        {
            "t": t,
            "phase": "idle_before_load",
            "wired_mb": 2000.0,
            "free_pct": 46,
            "pressure_level": "normal",
        }
        for t in (0.0, 0.2, 0.4)
    ]
    levels = ["normal", "warn", "critical", "critical", "critical", "warn", "critical", "normal"]
    wired = [2010.0, 2400.0, 3050.0, 3040.0, 2900.0, 2100.0, 2100.0, 2050.0]
    free = [44, 30, 22, 23, 25, 28, 19, 40]
    for i, (level, w, f) in enumerate(zip(levels, wired, free, strict=True)):
        rows.append(
            {
                "t": round(0.6 + 0.2 * i, 1),
                "phase": "load" if i < 3 else "generate",
                "wired_mb": w,
                "free_pct": f,
                "pressure_level": level,
                "footprint_mb": 250.0 + i,
                "lifetime_max_footprint_mb": 262.0,
                "rss_mb": 710.0,
            }
        )
    return rows


def test_model_memory_counts_wired_metal_memory() -> None:
    data = results(model={"id": "m", "name": "M", "tier": "B"})
    data["memory"]["timeline"] = _load_timeline()
    data["memory"]["gguf_resident"] = [{"when": "after_load", "pct": 93.0, "mb": 480.0}]
    s = summarise(data)
    m = s["memory"]
    assert m["peak_child_footprint_mb"] == 262.0
    assert m["wired_baseline_mb"] == 2000.0 and m["peak_wired_increase_mb"] == 1050.0
    assert m["gguf_resident_peak_mb"] == 480.0
    # max(262 + 480, 1050): the wired step decides.
    assert m["peak_model_memory_mb"] == 1050.0 and m["peak_model_memory_basis"] == "wired_increase"
    assert m["min_free_pct"] == 19 and m["max_free_pct_drop"] == 27.0
    assert m["baseline_free_pct_median"] == 46
    # Three critical samples in a row (0.6 s), then one more after a warn.
    assert m["longest_critical_s"] == pytest.approx(0.6)
    assert m["seconds_at_critical"] == pytest.approx(0.8)
    assert m["seconds_at_warn"] == pytest.approx(0.4)
    assert m["sample_hz"] == pytest.approx(5.0)
    b = s["budgets"]
    assert b["peak_model_memory_mb_tier_B"]["value"] == 1050.0
    assert b["peak_model_memory_mb_tier_B"]["result"] == "FAIL"  # over the 1 GB hard limit
    # The old measure (max footprint, RSS) would have passed.
    old = b["child_footprint_or_rss_peak_mb_tier_B"]
    assert old["value"] == 710.0 and old["would_be"] == "pass" and old["result"] == "comparison"
    md = render_markdown([s])
    assert "| peak_model_memory_mb_tier_B | 1,050 | 1,000 | FAIL |" in md
    assert "| child_footprint_or_rss_peak_mb_tier_B | 710 | 1,000 | comparison (pass) |" in md
    assert "**Peak model memory 1,050 MB** (wired_increase)" in md
    assert "largest drop 27 points" in md


def test_model_memory_without_wired_figures_uses_footprint_and_gguf() -> None:
    data = results(model={"id": "m", "name": "M", "tier": "B"})
    data["memory"]["timeline"] = [
        {"t": 0.0, "phase": "load", "footprint_mb": 300.0, "free_pct": 50},
        {"t": 0.2, "phase": "generate", "footprint_mb": 320.0, "free_pct": 48},
    ]
    data["memory"]["gguf_resident"] = [{"when": "after_load", "pct": 90.0, "mb": 450.0}]
    data["memory"]["baseline"]["free_pct"] = 52
    m = summarise(data)["memory"]
    assert m["peak_wired_increase_mb"] is None
    assert m["peak_model_memory_mb"] == 770.0
    assert m["peak_model_memory_basis"] == "footprint_plus_gguf"
    assert m["max_free_pct_drop"] == 4.0  # against the baseline snapshot
    assert summarise(data)["budgets"]["peak_model_memory_mb_tier_B"]["result"] == "pass"


def test_pressure_time_ignores_sampler_gaps() -> None:
    from llm_spike.summary import pressure_time  # noqa: PLC0415

    rows: list[dict[str, Any]] = [
        {"t": 0.0, "pressure_level": "critical"},
        {"t": 10.0, "pressure_level": "critical"},  # the sampler stalled for 10 s
        {"t": 10.2, "pressure_level": None},
        {"t": 10.4, "pressure_level": "normal"},
    ]
    out = pressure_time(rows)
    assert out["longest_critical_s"] == pytest.approx(1.2)  # 1.0 s cap + 0.2 s
    assert out["seconds_unknown"] == pytest.approx(0.2)
    assert pressure_time(rows[:1]) == {}


def test_backend_and_threads_in_settings() -> None:
    s = summarise(results(settings={"gpu_layers": 0, "threads": 4}))
    # Older results have only gpu_layers: the backend is derived from it.
    assert s["settings"]["backend"] == "cpu" and s["settings"]["n_gpu_layers"] == 0
    assert s["settings"]["threads"] == 4 and s["settings"]["threads_batch"] is None
    assert "backend **cpu** (n_gpu_layers 0); threads 4, batch threads default" in (
        render_markdown([s])
    )
    s = summarise(results(settings={"n_gpu_layers": -1, "backend": "metal"}))
    assert s["settings"]["backend"] == "metal"
    unknown = summarise(results())["settings"]
    assert unknown["backend"] is None and unknown["n_gpu_layers"] is None
    assert unknown["cpu_repack"] is None
    assert "cpu_repack" not in render_markdown([summarise(results())])


def test_cpu_repack_on_the_backend_line() -> None:
    off = summarise(results(settings={"n_gpu_layers": 0, "threads": 4, "cpu_repack": False}))
    assert off["settings"]["cpu_repack"] is False
    md = render_markdown([off])
    assert "threads 4, batch threads default; cpu_repack **off**" in md
    on = summarise(results(settings={"n_gpu_layers": 0, "cpu_repack": True}))
    assert "; cpu_repack on" in render_markdown([on])


# --- CPU ---------------------------------------------------------------------------

CPU_KEYS = {
    "child_cpu_pct_mean",
    "child_cpu_pct_p95",
    "child_cpu_pct_max",
    "child_cpu_pct_generate_mean",
    "child_cpu_pct_generate_window_mean",
    "child_cpu_pct_generate_window_p95",
    "system_cpu_pct_mean",
    "system_cpu_pct_max",
    "system_cpu_pct_generate_mean",
    "generate_windows",
    "implausible_windows",
    "cpu_count",
}
COUNT_KEYS = {"generate_windows": 0, "implausible_windows": 0}


def test_cpu_windows_are_about_one_second() -> None:
    from llm_spike.summary import cpu_windows  # noqa: PLC0415

    # 5 Hz: the child burns 0.5 s of CPU per second, then 2 s per second (two cores).
    rows: list[dict[str, Any]] = []
    cpu = 0.0
    for i in range(11):
        t = round(0.2 * i, 1)
        cpu += 0.1 if t <= 1.0 else 0.4
        rows.append(
            {
                "t": t,
                "child_cpu_s": cpu,
                "cpu_busy_ticks": 100 * i,
                "cpu_total_ticks": 400 * i,
            }
        )
    child, system = cpu_windows(rows)
    assert child == pytest.approx([50.0, 200.0])
    assert system == pytest.approx([25.0, 25.0])


def test_cpu_windows_restart_when_the_child_is_gone() -> None:
    from llm_spike.summary import cpu_windows  # noqa: PLC0415

    rows: list[dict[str, Any]] = [
        {"t": 0.0, "child_cpu_s": 5.0},
        {"t": 0.6},  # killed: no reading
        {"t": 1.2, "child_cpu_s": 0.1},  # a new child, counting from zero
        {"t": 2.2, "child_cpu_s": 0.6},
        {"t": 3.2, "child_cpu_s": 0.2},  # went backwards: no value
        {"t": 4.2, "child_cpu_s": 1.2},
    ]
    child, system = cpu_windows(rows)
    assert child == pytest.approx([50.0, 100.0]) and system == []


def test_cpu_windows_never_span_two_children() -> None:
    from llm_spike.summary import cpu_windows  # noqa: PLC0415

    # A restart between two readings, with the new child's counter already past the old
    # one's: without the pid the window would read 300 % of a core.
    rows: list[dict[str, Any]] = [
        {"t": 0.0, "pid": 100, "child_cpu_s": 1.0},
        {"t": 1.0, "pid": 100, "child_cpu_s": 1.5},
        {"t": 2.0, "pid": 200, "child_cpu_s": 4.5},  # another child: no value
        {"t": 3.0, "pid": 200, "child_cpu_s": 5.5},
    ]
    child, _ = cpu_windows(rows)
    assert child == pytest.approx([50.0, 100.0])
    # Rows from before the pid was recorded are read as before.
    old = [{k: v for k, v in r.items() if k != "pid"} for r in rows]
    assert cpu_windows(old)[0] == pytest.approx([50.0, 300.0, 100.0])


def test_cpu_use_in_the_summary() -> None:
    data = results(host={"cpu_count": 8})
    data["memory"]["timeline"] = [
        # Before the load: left out.
        {"t": 0.0, "phase": "idle_before_load", "cpu_busy_ticks": 0, "cpu_total_ticks": 0},
        {"t": 1.0, "phase": "idle_before_load", "cpu_busy_ticks": 1000, "cpu_total_ticks": 1000},
        {
            "t": 2.0,
            "phase": "load",
            "child_cpu_s": 0.0,
            "cpu_busy_ticks": 1000,
            "cpu_total_ticks": 1000,
        },
        {
            "t": 3.0,
            "phase": "generate",
            "child_cpu_s": 3.0,
            "cpu_busy_ticks": 1400,
            "cpu_total_ticks": 1800,
        },
        {
            "t": 4.0,
            "phase": "generate",
            "child_cpu_s": 4.0,
            "cpu_busy_ticks": 1600,
            "cpu_total_ticks": 2600,
        },
    ]
    for i, t in enumerate(data["turns"]):
        t["child_cpu_pct"] = 300.0 if i % 2 else 100.0
    s = summarise(data)
    c = s["cpu"]
    assert set(c) == CPU_KEYS
    assert c["child_cpu_pct_mean"] == 200.0 and c["child_cpu_pct_max"] == 300.0
    assert c["child_cpu_pct_p95"] == 300.0
    assert c["system_cpu_pct_mean"] == 37.5 and c["system_cpu_pct_max"] == 50.0
    assert c["child_cpu_pct_generate_mean"] == 193.3  # 8 turns at 100, 7 at 300
    # Generating: only the window from t=3 to t=4 (the load-to-generate one is left out).
    assert c["child_cpu_pct_generate_window_mean"] == 100.0
    assert c["child_cpu_pct_generate_window_p95"] == 100.0
    assert c["system_cpu_pct_generate_mean"] == 25.0
    assert c["generate_windows"] == 1 and c["implausible_windows"] == 0
    assert c["cpu_count"] == 8
    md = render_markdown([s])
    assert "## 7a. CPU" in md and "Child % whole run mean / p95 / max" in md
    assert "| 100 / 100 (1) | 25 | 193 | 200 / 300 / 300 | 37.5 / 50 | 8 | 0 |" in md


def test_cpu_use_is_none_when_unavailable() -> None:
    s = summarise(results())
    assert s["cpu"] == {**dict.fromkeys(CPU_KEYS), **COUNT_KEYS}
    assert "## 7a. CPU" in render_markdown([s])


def generate_run_rows(scoring_gap_s: float) -> list[dict[str, Any]]:
    """Two turns at 200 % of a core (5 Hz, 2 s each) with a scoring gap between them in
    which the child idles, then an unload wait: the same generation, any run length."""
    rows: list[dict[str, Any]] = []
    t, cpu, ticks = 0.0, 0.0, 0
    for phase, seconds, rate, busy in (
        ("load", 1.0, 1.0, 0.5),
        ("generate", 2.0, 2.0, 0.25),
        ("between_turns", scoring_gap_s, 0.0, 0.1),
        ("generate", 2.0, 2.0, 0.25),
        ("unload", scoring_gap_s, 0.0, 0.1),
    ):
        for _ in range(round(seconds / 0.2)):
            rows.append(
                {
                    "t": round(t, 3),
                    "phase": phase,
                    "pid": 7,
                    "child_cpu_s": round(cpu, 4),
                    "cpu_busy_ticks": round(ticks * busy),
                    "cpu_total_ticks": ticks,
                }
            )
            t += 0.2
            cpu += 0.2 * rate
            ticks += 80
    return rows


def test_generate_phase_cpu_does_not_depend_on_run_length() -> None:
    short = results(host={"cpu_count": 8})
    short["memory"]["timeline"] = generate_run_rows(scoring_gap_s=1.0)
    long = results(host={"cpu_count": 8})
    long["memory"]["timeline"] = generate_run_rows(scoring_gap_s=20.0)
    a, b = summarise(short)["cpu"], summarise(long)["cpu"]
    # Whole run: the idle gaps pull the mean down, more so in the longer run.
    assert a["child_cpu_pct_mean"] > b["child_cpu_pct_mean"]
    # Generating: the same 200 % in both, from windows wholly inside a turn.
    for c in (a, b):
        assert c["child_cpu_pct_generate_window_mean"] == pytest.approx(200.0)
        assert c["child_cpu_pct_generate_window_p95"] == pytest.approx(200.0)
        assert c["generate_windows"] == 2


def test_generate_windows_never_span_two_children() -> None:
    from llm_spike.summary import cpu_windows  # noqa: PLC0415

    rows: list[dict[str, Any]] = [
        {"t": 0.0, "phase": "generate", "pid": 1, "child_cpu_s": 1.0},
        {"t": 1.0, "phase": "generate", "pid": 1, "child_cpu_s": 2.0},
        {"t": 2.0, "phase": "generate", "pid": 2, "child_cpu_s": 9.0},
        {"t": 3.0, "phase": "generate", "pid": 2, "child_cpu_s": 10.0},
        {"t": 4.0, "phase": "between_turns", "pid": 2, "child_cpu_s": 10.0},
        {"t": 5.0, "phase": "generate", "pid": 2, "child_cpu_s": 11.0},
    ]
    child, _ = cpu_windows(rows, phase="generate")
    assert child == pytest.approx([100.0, 100.0])


def test_implausible_child_cpu_is_dropped_and_counted() -> None:
    from llm_spike.summary import child_cpu_pct_limit  # noqa: PLC0415

    assert child_cpu_pct_limit(8) == pytest.approx(880.0)
    assert child_cpu_pct_limit(None) is None
    data = results(host={"cpu_count": 2})  # at most 220 % of a core
    data["memory"]["timeline"] = [
        {"t": 0.0, "phase": "generate", "pid": 5, "child_cpu_s": 0.0},
        {"t": 1.0, "phase": "generate", "pid": 5, "child_cpu_s": 1.5},  # 150 %
        {"t": 2.0, "phase": "generate", "pid": 5, "child_cpu_s": 6.5},  # 500 %: impossible
        {"t": 3.0, "phase": "generate", "pid": 5, "child_cpu_s": 8.5},  # 200 %
    ]
    for i, t in enumerate(data["turns"]):
        t["child_cpu_pct"] = 900.0 if i == 0 else 100.0
    c = summarise(data)["cpu"]
    assert c["child_cpu_pct_max"] == 200.0 and c["child_cpu_pct_mean"] == 175.0
    assert c["child_cpu_pct_generate_window_mean"] == 175.0
    assert c["child_cpu_pct_generate_mean"] == 100.0
    # One whole-run window, the same generate window, and one turn.
    assert c["implausible_windows"] == 3
    # Without a CPU count nothing can be judged, so nothing is dropped.
    data["host"] = {}
    c = summarise(data)["cpu"]
    assert c["child_cpu_pct_max"] == 500.0 and c["implausible_windows"] == 0


def test_timeline_truncation_is_reported() -> None:
    from llm_spike.summary import TIMELINE_MAX_ROWS  # noqa: PLC0415

    assert summarise(results())["timeline_truncated"] is False
    data = results()
    data["memory"]["sampling"] = {"timeline_truncated": True}
    s = summarise(data)
    assert s["timeline_truncated"] is True
    assert "**Timeline truncated:**" in render_markdown([s])
    # Older results did not record it: a timeline at the cap was truncated.
    old = results()
    old["memory"]["timeline"] = [
        {"t": 0.2 * i, "phase": "generate"} for i in range(TIMELINE_MAX_ROWS)
    ]
    assert summarise(old)["timeline_truncated"] is True


# --- recovery after unload -----------------------------------------------------------

RECOVERY_KEYS = {
    "wired_after_unload_delta_mb",
    "free_pct_after_unload",
    "free_pct_baseline",
    "recover_s",
}


def test_is_recovered_and_recover_seconds() -> None:
    from llm_spike.summary import is_recovered, recover_seconds  # noqa: PLC0415

    assert is_recovered({"wired_mb": 2090.0, "free_pct": 42}, 2000.0, 46) is True
    assert is_recovered({"wired_mb": 2200.0, "free_pct": 46}, 2000.0, 46) is False
    assert is_recovered({"wired_mb": 2000.0, "free_pct": 40}, 2000.0, 46) is False
    assert is_recovered({"free_pct": 44}, 2000.0, 46) is True  # Linux: no wired figure
    assert is_recovered({}, 2000.0, 46) is None
    assert is_recovered({"wired_mb": 1.0}, None, None) is None
    rows: list[dict[str, Any]] = [
        {"t": 9.8, "wired_mb": 2000.0, "free_pct": 46},  # before the unload: not counted
        {"t": 10.2, "wired_mb": 2600.0, "free_pct": 30},
        {"t": 10.4, "wired_mb": 2150.0, "free_pct": 39},
        {"t": 10.6, "wired_mb": 2080.0, "free_pct": 43},
        {"t": 20.0, "wired_mb": 2000.0, "free_pct": 46},  # after the window
    ]
    assert recover_seconds(rows, 10.0, 12.0, 2000.0, 46) == pytest.approx(0.6)
    assert recover_seconds(rows, 10.0, 10.5, 2000.0, 46) is None
    assert recover_seconds(rows, 10.0, 12.0, None, None) is None


def test_recovery_after_unload_in_the_summary() -> None:
    data = results()
    data["memory"]["timeline"] = [
        {"t": 0.0, "phase": "idle_before_load", "wired_mb": 2000.0, "free_pct": 46},
        {"t": 0.2, "phase": "idle_before_load", "wired_mb": 2010.0, "free_pct": 46},
        {"t": 5.0, "phase": "generate", "wired_mb": 3000.0, "free_pct": 25},
        {"t": 10.2, "phase": "unload", "wired_mb": 2500.0, "free_pct": 33},
        {"t": 10.4, "phase": "unload", "wired_mb": 2060.0, "free_pct": 42},
        {"t": 12.6, "phase": "reload", "wired_mb": 3000.0, "free_pct": 25},
    ]
    data["unload"] = {
        "how": "unload",
        "system_after_2s": {"wired_mb": 2040.0, "free_pct": 44, "pressure_level": "normal"},
        "recovery_window": {"start_t": 10.0, "end_t": 12.2},
    }
    r = summarise(data)["recovery"]
    assert r["wired_after_unload_delta_mb"] == 35.0  # 2040 - median(2000, 2010)
    assert r["free_pct_after_unload"] == 44 and r["free_pct_baseline"] == 46
    assert r["recover_s"] == pytest.approx(0.4)
    md = render_markdown([summarise(data)])
    assert "After unload (2 s): wired 35 MB" in md and "after 0.4 s" in md


def test_recovery_after_unload_is_none_when_unmeasured() -> None:
    r = summarise(results())["recovery"]
    assert set(r) >= RECOVERY_KEYS
    assert all(r[k] is None for k in RECOVERY_KEYS)
    # Killed instead of unloaded: no recovery time.
    data = results()
    data["unload"] = {"how": "kill", "recovery_window": {"start_t": 0.0, "end_t": 9.0}}
    assert summarise(data)["recovery"]["recover_s"] is None


def no_reply(i: int, outcome: str, *, cold: bool = False) -> dict[str, Any]:
    """A turn that produced no reply (as the runner records it: no check, no timings)."""
    return {
        "prompt_id": f"x{i:02}",
        "kind": "companion",
        "order": "expression_first",
        "mode": "grammar",
        "cold": cold,
        "outcome": outcome,
        "fell_back": True,
    }


def test_timed_out_and_errored_turns_are_counted_and_timeouts_are_slow() -> None:
    data = results(settings={"turn_timeout_s": 30.0})
    base = summarise(data)["totals"]
    assert base["turns_timed_out"] == 0 and base["turns_errored"] == 0
    data["turns"] += [
        no_reply(1, "timeout"),
        no_reply(2, "timeout"),
        no_reply(3, "timeout", cold=True),  # cold: counted, but not a warm latency
        no_reply(4, "crash"),
        {**no_reply(5, "error"), "error": "decode_failed"},
    ]
    s = summarise(data)
    t = s["totals"]
    assert t["turns_timed_out"] == 3 and t["turns_errored"] == 2
    assert t["failed_turns"] == 5
    assert t["turn_timeout_s"] == 30.0 and t["turn_timeout_recorded"] is True
    # 13 scored warm turns (1.3 to 2.1 s) and two at 30 s: the p95 is a timeout.
    assert t["total_warm_p95_s"] == 30.0
    assert t["total_warm_p50_s"] == base["total_warm_p50_s"]
    variant = s["variants"]["chat:grammar/expression_first"]
    assert variant["turns_timed_out"] == 3 and variant["turns_errored"] == 2
    assert variant["total_warm_p95_s"] == 30.0
    md = render_markdown([s])
    assert "Timed out / errored turns" in md and "| 3 / 2 |" in md
    assert "counts a timed-out turn at the turn timeout" in md
    assert "3 turn(s) timed out (counted at 30 s), 2 errored or crashed" in md


def test_old_results_without_a_turn_timeout_assume_the_default() -> None:
    from llm_spike.summary import DEFAULT_TURN_TIMEOUT_S  # noqa: PLC0415

    data = results()
    data["turns"].append(no_reply(1, "timeout"))
    s = summarise(data)
    assert s["totals"]["turn_timeout_s"] == DEFAULT_TURN_TIMEOUT_S
    assert s["totals"]["turn_timeout_recorded"] is False
    assert s["totals"]["total_warm_p95_s"] == DEFAULT_TURN_TIMEOUT_S
    assert "(counted at 120 s; the default, not recorded)" in render_markdown([s])


def test_run_level_latency_swap_growth_and_pressure_time_are_named() -> None:
    s = summarise(results())
    # Warm turns only (the cold first turn is left out), every variant together.
    assert s["totals"]["total_warm_p50_s"] == pytest.approx(1.5)
    assert s["totals"]["total_warm_p95_s"] == pytest.approx(2.1)
    m = s["memory"]
    assert m["swap_used_max_increase_mb"] == 200.0  # 6200 at most, 6000 before the load
    # Too few timed samples for pressure time: the keys are there, and None.
    for key in ("longest_critical_s", "seconds_at_warn", "seconds_at_critical"):
        assert key in m and m[key] is None
    md = render_markdown([s])
    assert "| Total p50 / p95 s |" in md and "| 1.5 / 2.1 |" in md
    data = results()
    data["memory"]["baseline"].pop("swap_used_mb")
    assert summarise(data)["memory"]["swap_used_max_increase_mb"] is None
