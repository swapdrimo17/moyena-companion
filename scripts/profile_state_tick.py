"""Phase 3.1, item 8: profile the human-state tick inside the real app.

Usage:  uv run python scripts/profile_state_tick.py [--minutes 10] [--diagnostics]

Runs Moyena itself (real Qt event loop, real macOS idle/lock sensors, camera
off) and records, for every 1 s tick:

  * wall time of each stage: sleep check, sensor poll (IOKit idle time and
    screen-lock state), engine (split into evidence, baseline, presence,
    activity, fatigue, computer, policy), event publication;
  * CPU time of the tick on the UI thread (thread_time). A tick whose wall
    time is far above its CPU time was waiting, not computing: the thread
    was descheduled or blocked;
  * timer lateness: how late the tick started against its 1 s schedule;
  * garbage-collector pauses (gc.callbacks), and whether one overlapped a tick;
  * with --diagnostics, the diagnostics panel is open and its refresh() is
    timed as well.

Saves measurements/phase31-tick-profile-*.json with mean, median, p95, p99 and
max per stage and the ten slowest ticks with their breakdown. Nothing about
the user is recorded: only timings.
"""

from __future__ import annotations

import argparse
import gc
import json
import platform
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer

from moyena.app import MoyenaApp, create_qt_app

ENGINE_PARTS = (
    ("evidence", "evidence", "snapshot"),
    ("baseline", "baseline", "snapshot"),
    ("baseline_minute", "baseline", "add_minute"),
    ("presence", "presence", "update"),
    ("activity", "activity", "update"),
    ("fatigue", "fatigue", "update"),
    ("computer", "computer", "update"),
    ("policy", "policy", "decide"),
)


def stats(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ms = sorted(v * 1000 for v in values)

    def pct(p: float) -> float:
        return ms[min(len(ms) - 1, round(p / 100 * (len(ms) - 1)))]

    return {
        "n": len(ms),
        "mean_ms": round(statistics.fmean(ms), 3),
        "median_ms": round(pct(50), 3),
        "p95_ms": round(pct(95), 3),
        "p99_ms": round(pct(99), 3),
        "max_ms": round(ms[-1], 3),
    }


def main() -> int:  # noqa: PLR0915 (one linear script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10.0)
    ap.add_argument("--diagnostics", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()

    qt = create_qt_app(sys.argv[:1])
    config_path = Path(args.out) / "profile-config.toml"  # throwaway; not the user's config
    app = MoyenaApp(qt, config_path, diagnostics=args.diagnostics)
    engine = app.state.engine

    # Time engine sub-stages by wrapping bound methods on this instance only.
    current: dict[str, float] = {}

    def timed(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(*a: Any, **k: Any) -> Any:
            t0 = time.perf_counter()
            try:
                return fn(*a, **k)
            finally:
                current[name] = current.get(name, 0.0) + time.perf_counter() - t0

        return wrapper

    for name, owner, method in ENGINE_PARTS:
        obj = getattr(engine, owner)
        setattr(obj, method, timed(name, getattr(obj, method)))

    panel_refresh: list[float] = []

    # Garbage collection pauses.
    gc_pauses: list[tuple[float, float, int]] = []  # (start, seconds, generation)
    gc_start: list[float] = [0.0]

    def on_gc(phase: str, info: dict[str, int]) -> None:
        if phase == "start":
            gc_start[0] = time.perf_counter()
        else:
            gc_pauses.append(
                (gc_start[0], time.perf_counter() - gc_start[0], info.get("generation", -1))
            )

    gc.callbacks.append(on_gc)

    ticks: list[dict[str, float]] = []
    original_tick = app.state.tick
    last_start: list[float | None] = [None]
    t_zero = time.perf_counter()

    def profiled_tick() -> None:
        current.clear()
        start = time.perf_counter()
        late = None if last_start[0] is None else (start - last_start[0]) - 1.0
        last_start[0] = start
        original_tick()
        stage = dict(app.state.tick_stages[-1]) if app.state.tick_stages else {}
        stage.update(current)
        stage["timer_late"] = late if late is not None else 0.0
        stage["t"] = start - t_zero
        ticks.append(stage)

    app.state._timer.timeout.disconnect()
    app.state._timer.timeout.connect(profiled_tick)
    app.state.tick = profiled_tick  # type: ignore[method-assign]

    def on_started() -> None:
        if args.diagnostics:
            app.show_diagnostics()
            panel = app.diagnostics
            assert panel is not None
            original_refresh = panel.refresh

            def refresh() -> None:
                t0 = time.perf_counter()
                original_refresh()
                panel_refresh.append(time.perf_counter() - t0)

            panel.refresh = refresh  # type: ignore[method-assign]
            panel._timer.timeout.disconnect()
            panel._timer.timeout.connect(refresh)
        QTimer.singleShot(
            round(args.minutes * 60_000), lambda: app.lifecycle.request_quit("profile")
        )

    print(f"Profiling the state tick for {args.minutes:g} min. Use the Mac normally.", flush=True)
    app.run(on_started)
    gc.callbacks.remove(on_gc)

    keys = sorted({k for t in ticks for k in t if k not in ("at", "t")})
    per_stage = {k: stats([t[k] for t in ticks if k in t]) for k in keys}
    slowest = sorted(ticks, key=lambda t: t.get("total", 0.0), reverse=True)[:10]
    detail = []
    for t in slowest:
        at, total = t.get("at", 0.0), t.get("total", 0.0)
        overlapping = [
            (round(s * 1000, 2), g) for (st, s, g) in gc_pauses if st < at + total and st + s > at
        ]
        detail.append(
            {
                **{k: round(v * 1000, 3) for k, v in t.items() if k not in ("at", "t")},
                "t_s": round(t.get("t", 0.0), 1),
                "gc_during_tick_ms_gen": overlapping,
                "wall_minus_cpu_ms": round((total - t.get("cpu", 0.0)) * 1000, 3),
            }
        )
    report = {
        "machine": platform.platform(),
        "python": platform.python_version(),
        "minutes": args.minutes,
        "diagnostics_open": args.diagnostics,
        "sensors": {
            "idle": app.state.source.idle_available,
            "lock": app.state.source.lock_available,
        },
        "ticks": len(ticks),
        "stages_ms": per_stage,
        "diagnostics_refresh_ms": stats(panel_refresh),
        "gc": {
            "pauses": len(gc_pauses),
            "by_generation": {
                str(g): stats([s for (_, s, gg) in gc_pauses if gg == g]) for g in (0, 1, 2)
            },
        },
        "slowest_ticks_ms": detail,
        # Late starts are a scheduling question, not a computation one: when
        # they happened, and how many there were, says more than the maximum.
        "timer": {
            "type": app.state._timer.timerType().name,
            "late_over_50ms": sum(1 for t in ticks if t.get("timer_late", 0.0) > 0.05),
            "latest_starts": [
                {
                    "t_s": round(t.get("t", 0.0), 1),
                    "late_ms": round(t.get("timer_late", 0.0) * 1000, 1),
                    "total_ms": round(t.get("total", 0.0) * 1000, 2),
                }
                for t in sorted(ticks, key=lambda t: t.get("timer_late", 0.0), reverse=True)[:10]
            ],
        },
    }
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / f"phase31-tick-profile-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(report, indent=2))
    config_path.unlink(missing_ok=True)
    print(json.dumps(report, indent=2))
    print(f"\nSaved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
