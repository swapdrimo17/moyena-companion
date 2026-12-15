"""The run comparison: labels, numbers from stored or recomputed summaries, missing fields."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from llm_spike.compare import (
    DASH,
    compare,
    load_run,
    main,
    output_paths,
    render_markdown,
    run_label,
)
from llm_spike.schema import check_reply

GOOD = json.dumps({"expression": "happy", "text": "Hi", "animation": "none", "suggestion": "none"})


def full_summary(**overrides: Any) -> dict[str, Any]:
    """A stored summary with every field the comparison reads."""
    summary: dict[str, Any] = {
        "label": "camera-off",
        "camera": "off",
        "provider": "llama",
        "model": {"id": "qwen3.5-0.8b-q4km"},
        "settings": {"smoke": False, "backend": "metal", "n_gpu_layers": -1},
        "runtime": {"n_threads": 4, "n_threads_batch": 4},
        "spawn_and_load_s": 2.5,
        "load_s": 2.0,
        "budgets": {
            "ttft_warm_p50_s": {"value": 0.31},
            "ttft_warm_p95_s": {"value": 0.62},
            "decode_tok_s": {"value": 55.5},
            "ui_tick_max_ms": {"value": 14.2},
        },
        "variants": {"chat:grammar/expression_first": {"total_warm_p50_s": 1.2}},
        "memory": {
            "peak_child_footprint_mb": 812.4,
            "peak_wired_increase_mb": 640.0,
            "min_free_pct": 22.0,
            "seconds_at_warn": 1.5,
            "seconds_at_critical": 0.0,
            "swap_used_max_mb": 6250.0,
            "baseline_swap_used_mb": 6000.0,
        },
        "cpu": {
            "child_cpu_pct_mean": 85.0,
            "child_cpu_pct_p95": 110.0,
            "child_cpu_pct_max": 130.0,
            "child_cpu_pct_generate_mean": 95.0,
            "system_cpu_pct_mean": 30.0,
            "system_cpu_pct_max": 60.0,
            "cpu_count": 8,
        },
        "recovery": {
            "stages": {},
            "wired_after_unload_delta_mb": 12.0,
            "free_pct_after_unload": 41.0,
            "free_pct_baseline": 42.0,
            "recover_s": 1.8,
        },
        "cancellation": {"stop_latency_max_ms": 45.0},
        "display": {
            "grammar:all": {
                "turns": 100,
                "raw_format_valid": 0.99,
                "displayed_format_valid": 1.0,
                "fallback_rate": 0.12,
                "raw_reasoning_leaks": 0,
                "displayed_reasoning_leaks": 0,
            }
        },
        "totals": {"reasoning_leak_turns": 0},
    }
    summary.update(overrides)
    return summary


def write_run(tmp_path: Path, name: str, summary: dict[str, Any] | None, **results: Any) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    data: dict[str, Any] = {"provider": "llama", **results}
    if summary is not None:
        data["summary"] = summary
    (folder / "results.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


def test_labels() -> None:
    assert run_label({"backend": "metal", "n_threads": 4}, "off") == "Metal, camera off"
    assert run_label({"backend": "cpu", "n_threads": 4}, "on") == "CPU 4 threads, camera on"
    assert (
        run_label({"backend": "cpu", "n_threads": 4, "n_threads_batch": 8}, "off")
        == "CPU 4 threads (batch 8), camera off"
    )
    assert run_label({}, None) == f"backend {DASH}, camera {DASH}"


def test_full_summaries_are_read(tmp_path: Path) -> None:
    cpu = full_summary(camera="on", settings={"backend": "cpu", "n_gpu_layers": 0})
    runs = [
        load_run(write_run(tmp_path, "run-metal", full_summary())),
        load_run(write_run(tmp_path, "run-cpu", cpu) / "results.json"),
    ]
    out = compare(runs)
    metal, cpu_row = out["runs"]
    assert out["reference_run"] == "run-metal"
    assert metal["label"] == "Metal, camera off"
    assert cpu_row["label"] == "CPU 4 threads, camera on"
    assert cpu_row["settings"] == {
        "backend": "cpu",
        "n_gpu_layers": 0,
        "n_threads": 4,
        "n_threads_batch": 4,
    }
    m = metal["metrics"]
    assert m["load_s"] == 2.5  # spawn and load, as the budget row counts it
    assert m["ttft_warm_p50_s"] == 0.31 and m["ttft_warm_p95_s"] == 0.62
    assert m["total_warm_p50_s"] == 1.2  # one variant and no turns: that variant's figure
    assert m["swap_growth_mb"] == 250.0
    assert m["child_cpu_pct_p95"] == 110.0 and m["system_cpu_pct_max"] == 60.0
    assert m["wired_after_unload_delta_mb"] == 12.0 and m["recover_s"] == 1.8
    assert m["format_valid_displayed"] == 1.0 and m["fallback_rate"] == 0.12
    assert m["quality_mode"] == "grammar"
    assert not metal["summary_recomputed"]
    assert cpu_row["quality_differs_from_first"] == []
    md = render_markdown(out)
    assert "| Metal, camera off | qwen3.5-0.8b-q4km | `run-metal` | 2.5 | 0.31 / 0.62 |" in md
    assert "| 85 / 110 / 130 |" in md
    assert "Every run matches the first run" in md


def test_missing_fields_print_a_dash(tmp_path: Path) -> None:
    bare = {"label": "old", "model": {"id": "m"}}
    out = compare([load_run(write_run(tmp_path, "old-run", bare, provider="fake"))])
    row = out["runs"][0]
    assert row["label"] == f"backend {DASH}, camera {DASH}"
    assert all(v is None for v in row["metrics"].values())
    assert row["settings"]["backend"] is None
    md = render_markdown(out)
    line = next(x for x in md.splitlines() if x.startswith("| ") and "`old-run`" in x)
    cells = [c.strip() for c in line.strip("|").split("|")]
    assert cells[3:-1] == [DASH] * (len(cells) - 4)
    assert cells[-1] == DASH  # no notes
    data = json.loads(json.dumps(out))  # JSON-ready, None stays null
    assert data["runs"][0]["metrics"]["recover_s"] is None


def test_partial_cpu_and_recovery_blocks(tmp_path: Path) -> None:
    summary = full_summary(cpu={"child_cpu_pct_mean": 50.0}, recovery={"stages": {}})
    del summary["memory"]["swap_used_max_mb"]
    summary["memory"]["run_delta_swap_used_mb"] = 30.0
    out = compare([load_run(write_run(tmp_path, "r", summary))])
    m = out["runs"][0]["metrics"]
    assert m["child_cpu_pct_mean"] == 50.0 and m["child_cpu_pct_max"] is None
    assert m["recover_s"] is None
    assert m["swap_growth_mb"] == 30.0  # no peak: the end-of-run change
    md = render_markdown(out)
    assert f"| 50 / {DASH} / {DASH} |" in md


def test_backend_from_gpu_layers_when_not_recorded(tmp_path: Path) -> None:
    summary = full_summary(settings={"smoke": False}, runtime={})
    folder = write_run(tmp_path, "r", summary, settings={"gpu_layers": 0})
    row = compare([load_run(folder)])["runs"][0]
    assert row["settings"]["backend"] == "cpu" and row["settings"]["n_gpu_layers"] == 0
    assert row["label"] == "CPU, camera off"
    # Offloaded layers alone don't say which GPU backend ran.
    folder = write_run(tmp_path, "r2", summary, settings={"gpu_layers": -1})
    assert compare([load_run(folder)])["runs"][0]["settings"]["backend"] is None


def test_quality_difference_is_flagged(tmp_path: Path) -> None:
    worse = full_summary(settings={"backend": "cpu"}, runtime={"n_threads": 2})
    worse["display"]["grammar:all"].update(displayed_format_valid=0.98, raw_reasoning_leaks=2)
    same_but_fallbacks = full_summary(settings={"backend": "cpu"}, runtime={"n_threads": 4})
    same_but_fallbacks["display"]["grammar:all"]["fallback_rate"] = 0.3
    out = compare(
        [
            load_run(write_run(tmp_path, "a", full_summary())),
            load_run(write_run(tmp_path, "b", worse)),
            load_run(write_run(tmp_path, "c", same_but_fallbacks)),
        ]
    )
    assert out["runs"][0]["quality_differs_from_first"] == []
    assert out["runs"][1]["quality_differs_from_first"] == ["displayed format", "raw leaks"]
    assert out["runs"][2]["quality_differs_from_first"] == []
    md = render_markdown(out)
    assert "**differs from first run: displayed format, raw leaks**" in md
    assert "- **CPU 2 threads, camera off** (`b`): displayed format, raw leaks" in md


def test_missing_quality_figures_are_not_a_difference(tmp_path: Path) -> None:
    out = compare(
        [
            load_run(write_run(tmp_path, "a", full_summary())),
            load_run(write_run(tmp_path, "b", full_summary(display={}))),
        ]
    )
    assert out["runs"][1]["quality_differs_from_first"] == []
    assert out["runs"][1]["metrics"]["reasoning_leaks_raw"] == 0  # from the totals


def raw_turns() -> list[dict[str, Any]]:
    return [
        {
            "prompt_id": f"c{i}",
            "kind": "companion",
            "order": "expression_first",
            "mode": "grammar",
            "cold": i == 0,
            "ttft_s": 0.2 + i / 10,
            "total_s": 1.0 + i,
            "decode_tok_s": 40.0,
            "check": check_reply(GOOD).to_dict(),
        }
        for i in range(5)
    ]


def test_raw_results_are_summarised(tmp_path: Path) -> None:
    folder = write_run(
        tmp_path,
        "raw",
        None,
        camera="on",
        model={"id": "m", "tier": "B"},
        load={"spawn_and_load_s": 3.0, "info": {"backend": "cpu", "n_threads": 6}},
        turns=raw_turns(),
        cancellation=[{"outcome": "cancelled", "stop_latency_ms": 80.0}],
    )
    run = load_run(folder)
    assert run.recomputed
    row = compare([run])["runs"][0]
    assert row["label"] == "CPU 6 threads, camera on"
    m = row["metrics"]
    assert m["load_s"] == 3.0
    assert m["decode_tok_s"] == 40.0
    assert m["cancel_max_ms"] == 80.0
    # Warm turns only (the cold first turn is left out): totals 2, 3, 4, 5.
    assert m["total_warm_p50_s"] == 3.0 and m["total_warm_p95_s"] == 5.0
    assert m["ttft_warm_p50_s"] == pytest.approx(0.4)
    assert "summary recomputed" in row["notes"]


def test_rescored_results_are_summarised_again(tmp_path: Path) -> None:
    folder = write_run(
        tmp_path, "r", full_summary(), model={"id": "m"}, turns=raw_turns(), rescored={}
    )
    run = load_run(folder)
    assert run.recomputed
    assert compare([run])["runs"][0]["metrics"]["decode_tok_s"] == 40.0


def test_main_writes_markdown_and_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a = write_run(tmp_path, "a", full_summary())
    b = write_run(tmp_path, "b", full_summary(settings={"backend": "cpu"}))
    out = tmp_path / "report" / "cmp.md"
    assert main([str(a), str(b), "--out", str(out)]) == 0
    md = out.read_text(encoding="utf-8")
    data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert [r["run"] for r in data["runs"]] == ["a", "b"]
    assert "Metal, camera off" in md and "CPU 4 threads, camera off" in md
    assert "cmp.md" in capsys.readouterr().out
    folder = tmp_path / "into"
    assert main([str(a), "--out", str(folder)]) == 0
    assert (folder / "comparison.md").is_file() and (folder / "comparison.json").is_file()


def test_output_paths() -> None:
    assert output_paths(Path("x/c.md")) == (Path("x/c.md"), Path("x/c.json"))
    assert output_paths(Path("x/c.json")) == (Path("x/c.md"), Path("x/c.json"))
    assert output_paths(Path("x/c")) == (Path("x/c/comparison.md"), Path("x/c/comparison.json"))


def test_unreadable_run_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty), "--out", str(tmp_path / "c.md")]) == 2
    assert "no results.json" in capsys.readouterr().err
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "results.json").write_text("{not json", encoding="utf-8")
    assert main([str(bad), "--out", str(tmp_path / "c.md")]) == 2
    assert not (tmp_path / "c.md").exists()
