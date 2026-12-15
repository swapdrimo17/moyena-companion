"""Compare benchmark runs side by side: one row per run, labelled by backend, threads and camera.

    uv run llm-spike-compare RUN_A RUN_B [...] --out ~/Desktop/llm-compare.md \
        [--perception FILE.csv ...] [--app FILE.csv ...]

Each RUN is a results folder written by llm-spike-run (or the results.json inside one).
The numbers come from the summary stored in results.json; a results.json without one, or a
re-scored one (its stored summary predates the re-score), is summarised again with
summary.summarise(). Writes a markdown table and a JSON file with the same numbers.

Fields another change may not have written yet (the backend and thread settings, the CPU
figures, the recovery after unload) are read defensively: missing means "—" in the table
and null in the JSON. The first run is the quality reference: quality must not change with
the backend, so any run whose displayed format rate or reasoning-leak counts differ from
the first run's is flagged.

Optional per-run CSV files of samples taken while the run went on: `--perception` (the
app's camera pipeline: updates_per_s_all, updates_per_s_valid, inference_ms) and `--app`
(the Moyena app: cpu_pct, animation_fps, frame_ms). Each option is repeatable. A plain
FILE.csv goes to the runs in the order given (`-` skips a run); RUN=FILE.csv names the run
by its results folder's name. Rates are summarised by minimum and median, costs by median
and p95; a column the file lacks is missing, not zero.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from llm_spike.storage import home_relative
from llm_spike.summary import (
    cpu_use,
    percentile,
    prefix_cache_stats,
    summarise,
    timeline_truncated,
    turn_failures,
    turn_timeout,
    warm_total_latencies,
)

DASH = "\u2014"  # em dash: a missing number
RESULTS_FILE = "results.json"
# The display block whose numbers stand for quality: grammar-constrained turns (the product
# mode), else whatever mode the run has.
QUALITY_MODE = "grammar"
# Quality numbers that must match the first run's.
QUALITY_KEYS = {
    "format_valid_displayed": "displayed format",
    "reasoning_leaks_raw": "raw leaks",
    "reasoning_leaks_displayed": "displayed leaks",
}
BACKEND_NAMES = {"cpu": "CPU", "metal": "Metal"}


class CompareError(Exception):
    """A run folder or input file that cannot be read."""


@dataclass
class Run:
    name: str  # the results folder's name
    path: Path  # the results.json read
    results: dict[str, Any]
    summary: dict[str, Any]
    recomputed: bool  # the summary was made here, not read from results.json


def _get(data: Any, *keys: str) -> Any:
    """data[k1][k2]...; None if any level is missing or not a dict."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _first_number(*values: Any) -> float | None:
    for value in values:
        number = _number(value)
        if number is not None:
            return number
    return None


def load_run(path: Path) -> Run:
    """A results folder (or a results.json) and its summary."""
    file = path / RESULTS_FILE if path.is_dir() else path
    if not file.is_file():
        raise CompareError(f"{home_relative(path)}: no {RESULTS_FILE} here")
    try:
        results = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CompareError(f"{home_relative(file)}: cannot read: {exc}") from exc
    if not isinstance(results, dict):
        raise CompareError(f"{home_relative(file)}: not a results object")
    stored = results.get("summary")
    if isinstance(stored, dict) and "rescored" not in results:
        return Run(file.parent.name, file, results, stored, recomputed=False)
    return Run(file.parent.name, file, results, summarise(results), recomputed=True)


# --- settings and label --------------------------------------------------------------


def _setting(run: Run, key: str, *aliases: str) -> Any:
    """A run setting from wherever a version of the runner put it: the summary's settings
    and runtime, then the raw results' settings and the child's load info."""
    places = (
        _get(run.summary, "settings"),
        _get(run.summary, "runtime"),
        _get(run.results, "settings"),
        _get(run.results, "load", "info"),
    )
    for name in (key, *aliases):
        for place in places:
            value = _get(place, name)
            if value is not None:
                return value
    return None


def _int(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None and number.is_integer() else None


def run_settings(run: Run) -> dict[str, Any]:
    """backend ("cpu" or "metal"), n_gpu_layers, n_threads, n_threads_batch, cpu_repack
    and prefix_cache ("off" or "state"), or None."""
    layers = _int(_setting(run, "n_gpu_layers", "gpu_layers"))
    backend = _setting(run, "backend")
    if isinstance(backend, str) and backend.strip():
        backend = backend.strip().lower()
    elif layers == 0 and run.results.get("provider") == "llama":
        backend = "cpu"  # no layers offloaded: llama.cpp runs on the CPU, whatever the build
    else:
        backend = None
    return {
        "backend": backend,
        "n_gpu_layers": layers,
        # What llama.cpp reported using, else the run's --threads / --threads-batch.
        "n_threads": _int(_setting(run, "n_threads", "threads")),
        "n_threads_batch": _int(_setting(run, "n_threads_batch", "threads_batch")),
        "cpu_repack": _bool(_setting(run, "cpu_repack")),
        "prefix_cache": _prefix_mode(run),
    }


def _prefix_mode(run: Run) -> str | None:
    """The run's --prefix-cache (its settings, else the child's load info)."""
    for value in (_get(run.results, "settings", "prefix_cache"), _setting(run, "prefix_cache")):
        if isinstance(value, str):
            return value
        if isinstance(_get(value, "mode"), str):
            return str(value["mode"])
    return None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def run_label(settings: dict[str, Any], camera: Any) -> str:
    """For example "Metal, camera off", "CPU 4 threads, camera on" or
    "CPU 4 threads (batch 8), cpu_repack off, prefix cache, camera off" (only a setting
    that differs from the default is named)."""
    backend = settings.get("backend")
    text = BACKEND_NAMES.get(backend, str(backend)) if backend else f"backend {DASH}"
    threads, batch = settings.get("n_threads"), settings.get("n_threads_batch")
    if backend != "metal" and threads is not None:
        text += f" {threads} threads"
        if batch is not None and batch != threads:
            text += f" (batch {batch})"
    if settings.get("cpu_repack") is False:
        text += ", cpu_repack off"
    if settings.get("prefix_cache") == "state":
        text += ", prefix cache"
    camera_text = camera if isinstance(camera, str) and camera else DASH
    return f"{text}, camera {camera_text}"


# --- metrics -------------------------------------------------------------------------


def _budget(summary: dict[str, Any], name: str) -> float | None:
    return _number(_get(summary, "budgets", name, "value"))


def _total_latency(run: Run) -> tuple[float | None, float | None]:
    """Warm whole-reply latency p50 and p95 over every scored turn, a timed-out one at the
    turn timeout, as the summary counts them; from one variant's figures if no turns were
    kept."""
    turns = run.results.get("turns")
    if isinstance(turns, list) and turns:
        totals = warm_total_latencies(turns, turn_timeout(run.results)[0])
        return percentile(totals, 50), percentile(totals, 95)
    variants = _get(run.summary, "variants")
    if isinstance(variants, dict) and len(variants) == 1:
        only = next(iter(variants.values()))
        return _number(_get(only, "total_warm_p50_s")), _number(_get(only, "total_warm_p95_s"))
    return None, None


def _ui_tick_max(summary: dict[str, Any]) -> float | None:
    """The budget's figure (generate phase, tick included), else the worst phase."""
    budget = _budget(summary, "ui_tick_max_ms")
    if budget is not None:
        return budget
    lag = _get(summary, "ui_lag")
    phases = _get(lag, "phases")
    if not isinstance(phases, dict):
        return None
    worst = [m for p in phases.values() if (m := _number(_get(p, "max_ms"))) is not None]
    if not worst:
        return None
    return round(max(worst) + (_number(_get(lag, "tick_ms")) or 0.0), 2)


def _swap_growth(memory: Any) -> float | None:
    """The summary's peak swap used during the run minus the pre-load figure; None when
    the summary has no such figure (the end-of-run change is a different measure: swap
    grown and given back during the run would not show)."""
    return _number(_get(memory, "swap_used_max_increase_mb"))


def _failures(run: Run) -> dict[str, float | None]:
    """Turns that timed out and turns that errored or crashed: counted from the raw turns
    when the results have them, else the summary's totals."""
    turns = run.results.get("turns")
    if isinstance(turns, list) and turns:
        return {k: float(v) for k, v in turn_failures(turns).items()}
    return {
        key: _number(_get(run.summary, "totals", key))
        for key in ("turns_timed_out", "turns_errored")
    }


# The CPU figures compared. The generate-phase ones are the table's headline: the
# whole-run ones include load, scoring, trials and waits, so they depend on run length.
CPU_METRICS = (
    "child_cpu_pct_generate_window_mean",
    "child_cpu_pct_generate_window_p95",
    "system_cpu_pct_generate_mean",
    "child_cpu_pct_generate_mean",
    "generate_windows",
    "implausible_windows",
    "child_cpu_pct_mean",
    "child_cpu_pct_p95",
    "child_cpu_pct_max",
    "system_cpu_pct_mean",
    "system_cpu_pct_max",
    "cpu_count",
)


def _cpu(run: Run) -> dict[str, float | None]:
    """The CPU figures, worked out again from the raw sampler timeline when the results
    have one (so older runs get the generate-phase figures too), else the summary's."""
    timeline = _get(run.results, "memory", "timeline")
    cpu = cpu_use(run.results) if isinstance(timeline, list) and timeline else None
    if cpu is None:
        cpu = _get(run.summary, "cpu")
    return {key: _number(_get(cpu, key)) for key in CPU_METRICS}


def _prefix(run: Run) -> dict[str, Any]:
    """The prefix cache's figures, worked out again from the raw turns when the results
    have them (so a run without the cache gets its prompt tokens per turn), else the
    summary's `prefix_cache` block."""
    turns = run.results.get("turns")
    block = (
        prefix_cache_stats(run.results)
        if isinstance(turns, list) and turns
        else _get(run.summary, "prefix_cache")
    )
    total = _number(_get(block, "snapshot_bytes_total"))
    return {
        "prefix_hit_rate": _number(_get(block, "hit_rate")),
        "prefix_restore_p50_ms": _number(_get(block, "restore_ms_p50")),
        "prefix_restore_max_ms": _number(_get(block, "restore_ms_max")),
        "prefix_snapshot_mb": round(total / 1e6, 1) if total is not None else None,
        "prefix_failures": _number(_get(block, "failures")),
        "prefix_verify_failures": _number(_get(block, "verify", "failures")),
        "prefix_verify_not_run": _number(_get(block, "verify", "not_run")),
        # Information only (JSON): one-pass evaluation against the split reference.
        "prefix_verify_split_drift_max": _number(
            _get(block, "verify", "split_drift_logits_max_abs_diff")
        ),
        "prompt_tokens_evaluated_mean": _number(_get(block, "prompt_tokens_evaluated_mean")),
        "prompt_tokens_full_mean": _number(_get(block, "prompt_tokens_full_mean")),
    }


def _quality(summary: dict[str, Any]) -> dict[str, Any]:
    display = _get(summary, "display")
    display = display if isinstance(display, dict) else {}
    mode: str | None = QUALITY_MODE
    block = display.get(f"{mode}:all")
    if not isinstance(block, dict):
        others = sorted(k for k in display if k.endswith(":all"))
        mode = others[0].split(":")[0] if others else None
        block = display.get(others[0]) if others else None
    if not isinstance(block, dict) or not block.get("turns"):
        # Older runs or no displayed turns: only the raw leak count, from the totals.
        return {
            "quality_mode": None,
            "format_valid_raw": None,
            "format_valid_displayed": None,
            "fallback_rate": None,
            "reasoning_leaks_raw": _number(_get(summary, "totals", "reasoning_leak_turns")),
            "reasoning_leaks_displayed": None,
        }
    return {
        "quality_mode": mode,
        "format_valid_raw": _number(block.get("raw_format_valid")),
        "format_valid_displayed": _number(block.get("displayed_format_valid")),
        "fallback_rate": _number(block.get("fallback_rate")),
        "reasoning_leaks_raw": _number(block.get("raw_reasoning_leaks")),
        "reasoning_leaks_displayed": _number(block.get("displayed_reasoning_leaks")),
    }


def run_metrics(run: Run) -> dict[str, Any]:
    """Every compared number of one run; None where the run has no figure."""
    s = run.summary
    memory = _get(s, "memory")
    recovery = _get(s, "recovery")
    total_p50, total_p95 = _total_latency(run)
    load_s = _first_number(
        _get(s, "spawn_and_load_s"), _get(s, "load_s"), _budget(s, "model_load_s")
    )
    setup_s = _first_number(_get(s, "prefix_setup_s"), _get(run.results, "load", "prefix_setup_s"))
    return {
        "load_s": load_s,
        # The prefix cache's setup at load (scan and warm-up snapshots) is inside load_s.
        "prefix_setup_s": setup_s,
        "load_s_without_prefix_setup": (
            round(load_s - setup_s, 3) if load_s is not None and setup_s is not None else load_s
        ),
        "ttft_warm_p50_s": _first_number(
            _budget(s, "ttft_warm_p50_s"), _budget(s, "ttft_streamed_p50_s")
        ),
        "ttft_warm_p95_s": _budget(s, "ttft_warm_p95_s"),
        "decode_tok_s": _budget(s, "decode_tok_s"),
        "total_warm_p50_s": total_p50,
        "total_warm_p95_s": total_p95,
        **_failures(run),
        "peak_child_footprint_mb": _number(_get(memory, "peak_child_footprint_mb")),
        "peak_wired_increase_mb": _number(_get(memory, "peak_wired_increase_mb")),
        "min_free_pct": _number(_get(memory, "min_free_pct")),
        "seconds_at_warn": _number(_get(memory, "seconds_at_warn")),
        "seconds_at_critical": _number(_get(memory, "seconds_at_critical")),
        "swap_growth_mb": _swap_growth(memory),
        **_cpu(run),
        **{
            key: _number(_get(recovery, key))
            for key in (
                "wired_after_unload_delta_mb",
                "free_pct_after_unload",
                "free_pct_baseline",
                "recover_s",
            )
        },
        "ui_tick_max_ms": _ui_tick_max(s),
        "cancel_max_ms": _number(_get(s, "cancellation", "stop_latency_max_ms")),
        **_prefix(run),
        **_quality(s),
    }


def quality_differences(reference: dict[str, Any], metrics: dict[str, Any]) -> list[str]:
    """The quality numbers that differ from the reference run's (both known)."""
    out = []
    for key, name in QUALITY_KEYS.items():
        a, b = reference.get(key), metrics.get(key)
        if a is not None and b is not None and not math.isclose(a, b, abs_tol=1e-9):
            out.append(name)
    modes = (reference.get("quality_mode"), metrics.get("quality_mode"))
    if None not in modes and modes[0] != modes[1]:
        out.append("quality mode")
    return out


def _notes(run: Run, metrics: dict[str, Any]) -> list[str]:
    s = run.summary
    notes = []
    timed_out = int(metrics.get("turns_timed_out") or 0)
    errored = int(metrics.get("turns_errored") or 0)
    if timed_out or errored:
        notes.append(f"**{timed_out} turn(s) timed out, {errored} errored or crashed**")
    if s.get("timeline_truncated") or timeline_truncated(run.results):
        notes.append("sampler timeline truncated")
    implausible = int(metrics.get("implausible_windows") or 0)
    if implausible:
        notes.append(f"{implausible} implausible CPU value(s) dropped")
    if s.get("unavailable"):
        notes.append(str(s["unavailable"]))
    if _get(s, "settings", "smoke"):
        notes.append("smoke run")
    if s.get("interrupted"):
        notes.append("interrupted")
    if s.get("aborted"):
        notes.append(f"aborted: {s['aborted']}")
    if (_int(_setting(run, "prefix_cache_verify")) or 0) > 0:
        # Each verified turn also runs the request several more times between turns.
        notes.append("verify run, timings not comparable")
    verify_failed = int(metrics.get("prefix_verify_failures") or 0)
    if verify_failed:
        notes.append(f"**prefix cache verify failed on {verify_failed} turn(s)**")
    verify_not_run = int(metrics.get("prefix_verify_not_run") or 0)
    if verify_not_run:
        notes.append(f"**prefix cache verify not run on {verify_not_run} turn(s)**")
    cache = _get(s, "prefix_cache")
    if _get(cache, "enabled") is False and _get(cache, "mode") == "state":
        notes.append(f"prefix cache disabled: {_get(cache, 'disabled_reason')}")
    if run.recomputed:
        notes.append("summary recomputed")
    return notes


def compare(
    runs: list[Run],
    perception: list[Path | None] | None = None,
    app: list[Path | None] | None = None,
) -> dict[str, Any]:
    """The comparison as JSON-ready data: one entry per run, in the order given.
    `perception` and `app` hold one CSV path (or None) per run."""
    perception = perception or [None] * len(runs)
    app = app or [None] * len(runs)
    rows: list[dict[str, Any]] = []
    for run, perception_csv, app_csv in zip(runs, perception, app, strict=True):
        settings = run_settings(run)
        camera = run.summary.get("camera") or run.results.get("camera")
        metrics = run_metrics(run)
        rows.append(
            {
                "run": run.name,
                "path": home_relative(run.path),
                "label": run_label(settings, camera),
                "run_label": run.summary.get("label"),
                "model": _get(run.summary, "model", "id"),
                "provider": run.summary.get("provider"),
                "camera": camera,
                "settings": settings,
                "summary_recomputed": run.recomputed,
                "metrics": metrics,
                "perception": (
                    csv_stats(perception_csv, PERCEPTION_COLUMNS) if perception_csv else None
                ),
                "app": csv_stats(app_csv, APP_COLUMNS) if app_csv else None,
                "notes": _notes(run, metrics),
            }
        )
    for row in rows:
        row["quality_differs_from_first"] = (
            quality_differences(rows[0]["metrics"], row["metrics"]) if row is not rows[0] else []
        )
    return {"reference_run": rows[0]["run"] if rows else None, "runs": rows}


# --- perception and app samples (CSV) -----------------------------------------------

# (column, kind): a "rate" (higher is better) is summarised by its minimum and median, a
# "cost" (lower is better) by its median and p95.
PERCEPTION_COLUMNS = (
    ("updates_per_s_all", "rate"),
    ("updates_per_s_valid", "rate"),
    ("inference_ms", "cost"),
)
APP_COLUMNS = (("cpu_pct", "cost"), ("animation_fps", "rate"), ("frame_ms", "cost"))
SKIP = "-"


def _parse(cell: Any) -> float | None:
    if not isinstance(cell, str):
        return None
    try:
        number = float(cell.strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def csv_stats(path: Path, columns: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    """Minimum and median of each rate column, median and p95 of each cost column.
    Headers are matched without case or surrounding spaces; empty or non-numeric cells
    are skipped."""
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise CompareError(f"{home_relative(path)}: cannot read: {exc}") from exc
    values: dict[str, list[float]] = {name: [] for name, _ in columns}
    for row in rows:
        for key, cell in row.items():
            name = key.strip().lower() if isinstance(key, str) else None
            number = _parse(cell)
            if name in values and number is not None:
                values[name].append(number)
    out: dict[str, Any] = {"file": path.name, "samples": len(rows)}
    for name, kind in columns:
        found = values[name]
        middle = statistics.median(found) if found else None
        if kind == "rate":
            out[f"{name}_min"] = _round(min(found) if found else None)
            out[f"{name}_median"] = _round(middle)
        else:
            out[f"{name}_median"] = _round(middle)
            out[f"{name}_p95"] = _round(percentile(found, 95))
    return out


def assign_files(values: list[str], names: list[str], option: str) -> list[Path | None]:
    """One file (or none) per run. RUN=FILE.csv names the run by its folder's name; a plain
    FILE.csv goes to the next run in order, and `-` leaves that run without one."""
    out: list[Path | None] = [None] * len(names)
    position = 0
    for value in values:
        run, sep, rest = value.partition("=")
        if sep and run in names:
            # The shell leaves a ~ after "RUN=" alone.
            index, path = names.index(run), Path(rest).expanduser()
        elif sep and not Path(value).exists():
            raise CompareError(f"{option} {value}: no run folder named {run!r}")
        else:
            index, position = position, position + 1
            if index >= len(names):
                raise CompareError(f"{option}: more files than runs ({len(names)})")
            if value == SKIP:
                continue
            path = Path(value)
        if out[index] is not None:
            raise CompareError(f"{option}: two files for run {names[index]}")
        out[index] = path
    return out


# --- markdown ------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    number = _number(value)
    if number is None:
        return DASH
    if number.is_integer() and abs(number) < 1e15:
        return f"{int(number):,}"
    if abs(number) >= 100:
        return f"{number:,.0f}"
    return f"{number:.3g}"


def _cells(*values: Any) -> str:
    """Several numbers in one cell ("0.4 / 0.6"), or one dash when none is known."""
    if all(_number(v) is None for v in values):
        return DASH
    return " / ".join(_fmt(v) for v in values)


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


# (header, metric keys shown together in one cell)
COLUMNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Load s", ("load_s",)),
    ("Warm TTFT p50 / p95 s", ("ttft_warm_p50_s", "ttft_warm_p95_s")),
    ("Decode tok/s", ("decode_tok_s",)),
    ("Total latency p50 / p95 s", ("total_warm_p50_s", "total_warm_p95_s")),
    ("Timeouts / errors", ("turns_timed_out", "turns_errored")),
    ("Peak child footprint MB", ("peak_child_footprint_mb",)),
    ("Peak wired increase MB", ("peak_wired_increase_mb",)),
    ("Lowest free %", ("min_free_pct",)),
    ("s at warn / critical", ("seconds_at_warn", "seconds_at_critical")),
    ("Swap growth MB", ("swap_growth_mb",)),
    (
        "Child CPU % generating mean / p95",
        ("child_cpu_pct_generate_window_mean", "child_cpu_pct_generate_window_p95"),
    ),
    ("System CPU % generating mean", ("system_cpu_pct_generate_mean",)),
    ("Child CPU % per turn mean", ("child_cpu_pct_generate_mean",)),
    ("Wired after unload \u0394 MB", ("wired_after_unload_delta_mb",)),
    ("Free % after unload / baseline", ("free_pct_after_unload", "free_pct_baseline")),
    ("Recover s", ("recover_s",)),
    ("UI tick max ms", ("ui_tick_max_ms",)),
    ("Cancel max ms", ("cancel_max_ms",)),
    ("Prefix setup s / load s without it", ("prefix_setup_s", "load_s_without_prefix_setup")),
    ("Prefix hit rate", ("prefix_hit_rate",)),
    ("Restore p50 / max ms", ("prefix_restore_p50_ms", "prefix_restore_max_ms")),
    ("Snapshots MB", ("prefix_snapshot_mb",)),
    ("Prefix failures", ("prefix_failures",)),
    (
        "Prompt tokens evaluated / whole per turn",
        ("prompt_tokens_evaluated_mean", "prompt_tokens_full_mean"),
    ),
    ("Format valid raw / shown", ("format_valid_raw", "format_valid_displayed")),
    ("Fallback rate", ("fallback_rate",)),
    ("Leaks raw / shown", ("reasoning_leaks_raw", "reasoning_leaks_displayed")),
)


PERCEPTION_TABLE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Camera updates/s all min / median", ("updates_per_s_all_min", "updates_per_s_all_median")),
    (
        "Camera updates/s valid min / median",
        ("updates_per_s_valid_min", "updates_per_s_valid_median"),
    ),
    ("Inference ms median / p95", ("inference_ms_median", "inference_ms_p95")),
)
APP_TABLE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("App CPU % median / p95", ("cpu_pct_median", "cpu_pct_p95")),
    ("App fps min / median", ("animation_fps_min", "animation_fps_median")),
    ("App frame ms median / p95", ("frame_ms_median", "frame_ms_p95")),
)


def _columns(comparison: dict[str, Any]) -> list[tuple[str, str, tuple[str, ...]]]:
    """(block, header, keys) for every number column; the camera and app columns only
    when some run has such a file."""
    out = [("metrics", header, keys) for header, keys in COLUMNS]
    for block, table in (("perception", PERCEPTION_TABLE), ("app", APP_TABLE)):
        if any(row.get(block) for row in comparison["runs"]):
            out += [(block, header, keys) for header, keys in table]
    return out


def column_headers(comparison: dict[str, Any]) -> list[str]:
    return ["Run", "Model", "Folder", *(h for _, h, _ in _columns(comparison)), "Notes"]


def render_markdown(comparison: dict[str, Any]) -> str:
    rows = comparison["runs"]
    columns = _columns(comparison)
    headers = column_headers(comparison)
    lines = [
        "# Run comparison",
        "",
        f"{len(rows)} run{'' if len(rows) == 1 else 's'}. The first, "
        f"`{comparison.get('reference_run')}`, is the quality reference. "
        f"{DASH} means the run has no such figure.",
        "",
        "| " + " | ".join(headers) + " |",
        "|" + "---|" * len(headers),
    ]
    for row in rows:
        notes = list(row["notes"])
        if row["quality_differs_from_first"]:
            notes.insert(
                0,
                "**differs from first run: " + ", ".join(row["quality_differs_from_first"]) + "**",
            )
        cells = [
            row["label"],
            str(row["model"] or DASH),
            f"`{row['run']}`",
            *(_cells(*((row.get(block) or {}).get(k) for k in keys)) for block, _, keys in columns),
            "; ".join(notes) or DASH,
        ]
        lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
    flagged = [r for r in rows if r["quality_differs_from_first"]]
    lines += ["", "## Quality", ""]
    if flagged:
        lines += [
            f"- **{r['label']}** (`{r['run']}`): "
            + ", ".join(r["quality_differs_from_first"])
            + " differ from the first run"
            for r in flagged
        ]
    else:
        lines.append(
            "Every run matches the first run on displayed format rate and reasoning leaks "
            "(where both runs have the figure)."
        )
    lines += [
        "",
        "## Where the numbers come from",
        "",
        "- Load: spawn plus load wall time, the prefix cache's setup included (its "
        "vocabulary scan and warm-up snapshots: `Prefix setup s`, with the load without it "
        "beside it; equal to Load s without the cache). TTFT and decode: the budget rows "
        "(every warm turn that produced a first token). Total latency: whole-reply time of "
        "every scored warm turn, a timed-out warm turn counted at the run's turn timeout. "
        "Timeouts / errors: turns that timed out, and turns that errored or crashed (they "
        "have no latency); a run with any is flagged in Notes.",
        "- Memory: the summary's peak child footprint, peak wired increase over the pre-load "
        "baseline, lowest free %, seconds at warn and critical pressure; swap growth is the "
        "peak swap used minus the pre-load figure (`memory.swap_used_max_increase_mb`; "
        f"{DASH} when the summary lacks it).",
        "- CPU: child CPU % of one core and system busy % over ~1 s windows wholly in the "
        "generate phase of one child (worked out from the raw sampler timeline when the "
        "results have one, else the summary's `cpu` block); per turn: CPU time / wall time "
        "of each turn. The whole-run figures (`child_cpu_pct_mean`, `_p95`, `_max`, "
        "`system_cpu_pct_mean`, `_max`) are in the JSON only: they include load, scoring, "
        "trials and waits, so they depend on run length.",
        "- Recovery after unload: the summary's `recovery` block.",
        "- UI tick: the budget row (generate phase, tick included). Cancel: stop-flag "
        "latency, worst trial.",
        '- Prefix cache (`--prefix-cache state`, labelled "prefix cache"): hit rate over '
        "the turns it ran on, restore time, the snapshot store's total MB, failures "
        "(mismatch, restore failed, a snapshot larger than admission counted, or generate() "
        "evaluating the whole prompt anyway; each ran in full), and prompt tokens "
        "evaluated per turn against the whole prompt (equal "
        "without the cache); worked out from the raw turns when the results have them. "
        "A failed verify turn (the cached path against a clean context split at the same "
        "prefix boundary, which must match exactly) is flagged in Notes. How far a one-pass "
        "evaluation of the whole prompt drifts from that split is not a failure (different "
        "micro-batches run different kernels); it is in the JSON only "
        "(`prefix_verify_split_drift_max`). A run with `--prefix-cache-verify` is noted "
        '"verify run, timings not comparable" (the checks run between its turns), and '
        "verify runs that could not run (timeout, crash, no snapshot) are flagged.",
        f"- Quality: `{QUALITY_MODE}:all` in the raw-vs-displayed block (raw and displayed "
        "format-valid rate, fallback rate, reasoning-leak turns).",
    ]
    lines += [
        f"- {title} samples (`{row[block]['file']}`, {row[block]['samples']} rows): "
        f"{row['label']} (`{row['run']}`)"
        for block, title in (("perception", "Camera"), ("app", "App"))
        for row in rows
        if row.get(block)
    ]
    lines.append("")
    return "\n".join(lines)


# --- command line --------------------------------------------------------------------


def output_paths(out: Path) -> tuple[Path, Path]:
    """FILE.md or FILE.json: that file and its sibling; anything else is a folder that
    gets comparison.md and comparison.json."""
    if out.suffix in (".md", ".json"):
        return out.with_suffix(".md"), out.with_suffix(".json")
    return out / "comparison.md", out / "comparison.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare benchmark runs: one row per run (backend, threads, camera)."
    )
    parser.add_argument(
        "runs", nargs="+", type=Path, help="results folders (or results.json files)"
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="FILE.md (writes FILE.md and FILE.json) or a folder (comparison.md and .json)",
    )
    parser.add_argument(
        "--perception",
        action="append",
        default=[],
        metavar="[RUN=]FILE.csv",
        help="camera samples (updates_per_s_all, updates_per_s_valid, inference_ms) for one "
        "run; repeatable: plain files go to the runs in order ('-' skips a run), RUN=FILE "
        "names the run's results folder",
    )
    parser.add_argument(
        "--app",
        action="append",
        default=[],
        metavar="[RUN=]FILE.csv",
        help="Moyena app samples (cpu_pct, animation_fps, frame_ms); matched like --perception",
    )
    args = parser.parse_args(argv)
    try:
        runs = [load_run(path) for path in args.runs]
        names = [run.name for run in runs]
        perception = assign_files(args.perception, names, "--perception")
        app = assign_files(args.app, names, "--app")
        comparison = compare(runs, perception, app)
    except CompareError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    md_path, json_path = output_paths(args.out)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(render_markdown(comparison), encoding="utf-8")
    json_path.write_text(json.dumps(comparison, indent=1), encoding="utf-8")
    print(f"Comparison: {home_relative(md_path)} and {home_relative(json_path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
