"""The run comparison: labels, numbers from stored or recomputed summaries, missing fields."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from llm_spike.compare import (
    APP_COLUMNS,
    DASH,
    PERCEPTION_COLUMNS,
    CompareError,
    assign_files,
    compare,
    csv_stats,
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
            "swap_used_max_increase_mb": 250.0,
        },
        "cpu": {
            "child_cpu_pct_mean": 85.0,
            "child_cpu_pct_p95": 110.0,
            "child_cpu_pct_max": 130.0,
            "child_cpu_pct_generate_mean": 95.0,
            "child_cpu_pct_generate_window_mean": 105.0,
            "child_cpu_pct_generate_window_p95": 125.0,
            "system_cpu_pct_mean": 30.0,
            "system_cpu_pct_max": 60.0,
            "system_cpu_pct_generate_mean": 40.0,
            "generate_windows": 20,
            "implausible_windows": 0,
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
        "totals": {"reasoning_leak_turns": 0, "turns_timed_out": 0, "turns_errored": 0},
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
    no_repack = {"backend": "cpu", "n_threads": 4, "cpu_repack": False}
    assert run_label(no_repack, "off") == "CPU 4 threads, cpu_repack off, camera off"
    assert "repack" not in run_label({**no_repack, "cpu_repack": True}, "off")


def test_cpu_repack_from_the_settings_or_the_load_info(tmp_path: Path) -> None:
    summary = full_summary(settings={"backend": "cpu", "n_gpu_layers": 0, "cpu_repack": False})
    row = compare([load_run(write_run(tmp_path, "no-repack", summary))])["runs"][0]
    assert row["settings"]["cpu_repack"] is False
    assert row["label"] == "CPU 4 threads, cpu_repack off, camera off"
    # Not in the summary's settings: the child's load info says what it used.
    bare = full_summary(settings={"backend": "cpu", "n_gpu_layers": 0})
    folder = write_run(tmp_path, "info", bare, load={"info": {"cpu_repack": False}})
    assert compare([load_run(folder)])["runs"][0]["settings"]["cpu_repack"] is False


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
        "cpu_repack": None,
        "prefix_cache": None,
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
    # Generating (headline) CPU in the table; whole-run figures in the JSON only.
    assert "| 105 / 125 | 40 | 95 |" in md
    assert "Child CPU % generating mean / p95" in md and "130" not in md
    assert m["child_cpu_pct_mean"] == 85.0 and m["child_cpu_pct_max"] == 130.0
    assert m["turns_timed_out"] == 0 and m["turns_errored"] == 0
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
    del summary["memory"]["swap_used_max_increase_mb"]
    summary["memory"]["run_delta_swap_used_mb"] = 30.0
    out = compare([load_run(write_run(tmp_path, "r", summary))])
    m = out["runs"][0]["metrics"]
    assert m["child_cpu_pct_mean"] == 50.0 and m["child_cpu_pct_max"] is None
    assert m["recover_s"] is None
    # Only the summary's peak increase counts: not peak minus baseline worked out here,
    # and not the end-of-run change.
    assert m["swap_growth_mb"] is None
    assert m["child_cpu_pct_generate_window_mean"] is None
    md = render_markdown(out)
    assert f"| {DASH} | {DASH} | {DASH} |" in md  # no generate-phase or per-turn figures


def test_backend_from_gpu_layers_when_not_recorded(tmp_path: Path) -> None:
    summary = full_summary(settings={"smoke": False}, runtime={})
    folder = write_run(tmp_path, "r", summary, settings={"gpu_layers": 0})
    row = compare([load_run(folder)])["runs"][0]
    assert row["settings"]["backend"] == "cpu" and row["settings"]["n_gpu_layers"] == 0
    assert row["label"] == "CPU, camera off"
    # Offloaded layers alone don't say which GPU backend ran.
    folder = write_run(tmp_path, "r2", summary, settings={"gpu_layers": -1})
    assert compare([load_run(folder)])["runs"][0]["settings"]["backend"] is None


def test_threads_from_the_settings_when_llama_cpp_did_not_report_them(tmp_path: Path) -> None:
    summary = full_summary(
        settings={"backend": "cpu", "n_gpu_layers": 0, "threads": 4, "threads_batch": 8},
        runtime={},
    )
    row = compare([load_run(write_run(tmp_path, "r", summary))])["runs"][0]
    assert row["settings"]["n_threads"] == 4 and row["settings"]["n_threads_batch"] == 8
    assert row["label"] == "CPU 4 threads (batch 8), camera off"
    # Raw results only (no summary): the runner's settings keys.
    folder = write_run(
        tmp_path, "raw", None, settings={"gpu_layers": 0, "threads": 2}, model={"id": "m"}
    )
    raw = compare([load_run(folder)])["runs"][0]
    assert raw["settings"]["n_threads"] == 2 and raw["settings"]["n_threads_batch"] is None
    # What llama.cpp reported wins over the request.
    summary["runtime"] = {"n_threads": 6}
    row = compare([load_run(write_run(tmp_path, "r2", summary))])["runs"][0]
    assert row["settings"]["n_threads"] == 6 and row["settings"]["n_threads_batch"] == 8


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


def test_timeouts_and_errors_are_counted_and_flagged(tmp_path: Path) -> None:
    turns = raw_turns()
    turns += [
        {"prompt_id": "t1", "mode": "grammar", "order": "expression_first", "cold": False,
         "outcome": "timeout"},
        {"prompt_id": "t2", "mode": "grammar", "order": "expression_first", "cold": False,
         "outcome": "crash"},
    ]  # fmt: skip
    folder = write_run(
        tmp_path,
        "raw",
        None,
        model={"id": "m"},
        settings={"turn_timeout_s": 60.0},
        turns=turns,
    )
    clean = write_run(tmp_path, "clean", full_summary())
    out = compare([load_run(clean), load_run(folder)])
    ok, bad = out["runs"]
    m = bad["metrics"]
    assert m["turns_timed_out"] == 1 and m["turns_errored"] == 1
    # Warm totals 2, 3, 4, 5 and the timeout at 60 s.
    assert m["total_warm_p50_s"] == 4.0 and m["total_warm_p95_s"] == 60.0
    assert bad["notes"][0] == "**1 turn(s) timed out, 1 errored or crashed**"
    assert not any("timed out" in n for n in ok["notes"])
    md = render_markdown(out)
    assert "Timeouts / errors" in md and "| 4 / 60 | 1 / 1 |" in md
    assert "| 0 / 0 |" in md
    # A stored summary without raw turns: the summary's totals.
    stored = full_summary(totals={"turns_timed_out": 2, "turns_errored": 0})
    row = compare([load_run(write_run(tmp_path, "stored", stored))])["runs"][0]
    assert row["metrics"]["turns_timed_out"] == 2
    assert "**2 turn(s) timed out, 0 errored or crashed**" in row["notes"]


def test_generate_phase_cpu_from_the_raw_timeline(tmp_path: Path) -> None:
    # An older stored summary (no generate-phase keys) with the raw timeline: worked
    # out again from the timeline.
    timeline = [
        {"t": 0.0, "phase": "load", "pid": 3, "child_cpu_s": 0.0},
        {"t": 1.0, "phase": "generate", "pid": 3, "child_cpu_s": 0.5},
        {"t": 2.0, "phase": "generate", "pid": 3, "child_cpu_s": 2.5},
        {"t": 3.0, "phase": "generate", "pid": 3, "child_cpu_s": 4.5},
        {"t": 4.0, "phase": "between_turns", "pid": 3, "child_cpu_s": 4.5},
        {"t": 30.0, "phase": "settle", "child_cpu_s": 4.6},
    ]
    old_cpu = {"child_cpu_pct_mean": 85.0, "cpu_count": 8}
    folder = write_run(
        tmp_path,
        "r",
        full_summary(cpu=old_cpu),
        host={"cpu_count": 8},
        memory={"timeline": timeline},
    )
    m = compare([load_run(folder)])["runs"][0]["metrics"]
    assert m["child_cpu_pct_generate_window_mean"] == 200.0
    assert m["generate_windows"] == 2
    assert m["child_cpu_pct_mean"] == pytest.approx(112.5)  # load and the idle wait too


def test_implausible_cpu_values_are_noted(tmp_path: Path) -> None:
    cpu = {**full_summary()["cpu"], "implausible_windows": 2}
    row = compare([load_run(write_run(tmp_path, "r", full_summary(cpu=cpu)))])["runs"][0]
    assert "2 implausible CPU value(s) dropped" in row["notes"]
    assert "sampler timeline truncated" not in row["notes"]
    truncated = full_summary(timeline_truncated=True)
    row = compare([load_run(write_run(tmp_path, "t", truncated))])["runs"][0]
    assert "sampler timeline truncated" in row["notes"]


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


def write_csv(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_perception_csv_is_summarised(tmp_path: Path) -> None:
    rows = "\n".join(f"{20 + i},{18 + i},{30 + i}" for i in range(20))
    path = write_csv(
        tmp_path / "cam.csv", f" Updates_per_s_all ,updates_per_s_valid,inference_ms\n{rows}\n"
    )
    stats = csv_stats(path, PERCEPTION_COLUMNS)
    assert stats["samples"] == 20
    assert stats["updates_per_s_all_min"] == 20.0
    assert stats["updates_per_s_all_median"] == 29.5
    assert stats["updates_per_s_valid_min"] == 18.0
    assert stats["inference_ms_median"] == 39.5
    assert stats["inference_ms_p95"] == 48.0  # nearest rank: the 19th of 20


def test_app_csv_with_missing_columns_and_bad_cells(tmp_path: Path) -> None:
    path = write_csv(tmp_path / "app.csv", "t,cpu_pct,note\n0,12.5,x\n1,,y\n2,n/a\n3,20,z,extra\n")
    stats = csv_stats(path, APP_COLUMNS)
    assert stats["samples"] == 4
    assert stats["cpu_pct_median"] == 16.25 and stats["cpu_pct_p95"] == 20.0
    assert stats["animation_fps_min"] is None and stats["frame_ms_p95"] is None


def test_unreadable_csv_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(CompareError, match="cannot read"):
        csv_stats(tmp_path / "missing.csv", APP_COLUMNS)


def test_assign_files_by_order_and_by_name(tmp_path: Path) -> None:
    names = ["run-a", "run-b", "run-c"]
    assert assign_files(["x.csv", "-", "z.csv"], names, "--perception") == [
        Path("x.csv"),
        None,
        Path("z.csv"),
    ]
    assert assign_files(["run-c=c.csv"], names, "--app") == [None, None, Path("c.csv")]
    assert assign_files(["run-b=~/b.csv"], names, "--app")[1] == Path.home() / "b.csv"
    assert assign_files([], names, "--app") == [None, None, None]
    with pytest.raises(CompareError, match="more files than runs"):
        assign_files(["1", "2", "3", "4"], names, "--app")
    with pytest.raises(CompareError, match="two files for run run-a"):
        assign_files(["run-a=a.csv", "b.csv"], names, "--app")
    with pytest.raises(CompareError, match="no run folder named 'run-x'"):
        assign_files(["run-x=a.csv"], names, "--app")
    # A file whose own name has "=" in it still goes by order.
    odd = write_csv(tmp_path / "k=v.csv", "cpu_pct\n1\n")
    assert assign_files([str(odd)], names, "--app")[0] == odd


def test_samples_columns_in_the_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a = write_run(tmp_path, "a", full_summary())
    b = write_run(tmp_path, "b", full_summary(camera="on"))
    cam = write_csv(tmp_path / "cam.csv", "updates_per_s_all,inference_ms\n24,30\n22,50\n")
    app = write_csv(tmp_path / "app.csv", "cpu_pct,animation_fps\n15,60\n25,58\n")
    out = tmp_path / "c.md"
    code = main(
        [
            str(a),
            str(b),
            "--out",
            str(out),
            "--perception",
            f"b={cam}",
            "--app",
            "-",
            "--app",
            str(app),
        ]
    )
    assert code == 0
    data = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert data["runs"][0]["perception"] is None and data["runs"][0]["app"] is None
    assert data["runs"][1]["perception"]["updates_per_s_all_min"] == 22.0
    assert data["runs"][1]["perception"]["updates_per_s_valid_min"] is None
    assert data["runs"][1]["app"]["animation_fps_min"] == 58.0
    md = out.read_text(encoding="utf-8")
    assert "Camera updates/s all min / median" in md and "App fps min / median" in md
    line_a = next(x for x in md.splitlines() if x.startswith("| ") and "`a`" in x)
    line_b = next(x for x in md.splitlines() if x.startswith("| ") and "`b`" in x)
    assert f"| {DASH} | {DASH} | {DASH} | {DASH} | {DASH} | {DASH} |" in line_a
    assert f"| 22 / 23 | {DASH} | 40 / 50 | 20 / 25 | 58 / 59 | {DASH} |" in line_b
    assert "Camera samples (`cam.csv`, 2 rows)" in md
    # Without any sample file the table has no camera or app columns.
    assert main([str(a), "--out", str(tmp_path / "plain.md")]) == 0
    assert "Camera updates/s" not in (tmp_path / "plain.md").read_text(encoding="utf-8")
    assert main([str(a), "--out", str(out), "--app", "nope=x.csv"]) == 2
    assert "no run folder named 'nope'" in capsys.readouterr().err
