"""Phase 5B: what autonomous movement costs, as a same-seed A/B in one process.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/benchmark_movement.py
            [--seconds 20] [--rounds 3] [--seed 7] [--out measurements]

Each case builds a fresh character model (same seed, so the same ambient
clips) and overlay window, shows it (offscreen: nothing appears on a real
screen) and runs the real Qt event loop for ``--seconds``:

  baseline    the movement check in sync() bypassed, which is what 7fe965e
              does (the paint path is the same in both: the motion layer is
              only installed once movement is used)
  stationary  this branch with movement off, the default
  explore_on  movement on, but the selector never offered a trip (between
              trips, which is nearly all the time)
  moving      an exploration is started whenever none is running

Cases run interleaved, ``--rounds`` times, so drift in machine load affects
them alike (the order alternates each round); the medians are reported.
Every case runs the same 50 ms helper timer (it starts trips only in
"moving"), so that cost is common to all.

Per case: CPU (process CPU time / wall time, % of one core), timer wake-ups
per hour of the overlay's frame and deadline timers, frames per second,
paint time, the per-frame movement step (moving), and RSS. The camera is
never used; nothing about the user is measured.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from benchmark_perception import rss_mb
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from moyena.character.behaviours import EXPLORE
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer

CASES = ("baseline", "stationary", "explore_on", "moving")


def p50_ms(values: list[float]) -> float | None:
    return round(float(np.percentile(np.array(values) * 1000.0, 50)), 4) if values else None


def p95_ms(values: list[float]) -> float | None:
    return round(float(np.percentile(np.array(values) * 1000.0, 95)), 4) if values else None


def instrument(
    overlay: OverlayWindow, renderer: CharacterRenderer
) -> tuple[Counter[str], list[float], list[float]]:
    """Count timer wake-ups; time each paint and each movement step."""
    wakeups: Counter[str] = Counter()
    for name, timer in (("frame", overlay._frame_timer), ("deadline", overlay._deadline_timer)):
        timer.timeout.connect(lambda name=name: wakeups.update((name,)))
    paints: list[float] = []
    steps: list[float] = []
    paint, step = renderer.paint, overlay._step_motion

    def timed_paint(*a: Any, **k: Any) -> None:
        t0 = time.perf_counter()
        try:
            paint(*a, **k)
        finally:
            paints.append(time.perf_counter() - t0)

    def timed_step() -> None:
        t0 = time.perf_counter()
        try:
            step()
        finally:
            steps.append(time.perf_counter() - t0)

    renderer.paint = timed_paint  # type: ignore[method-assign]
    overlay._step_motion = timed_step  # type: ignore[method-assign]
    return wakeups, paints, steps


def run_case(case: str, seconds: float, seed: int) -> dict[str, Any]:
    model = CharacterModel(EventBus(), ambient=True, seed=seed)
    renderer = CharacterRenderer()
    overlay = OverlayWindow(model, renderer, height=120, idle_fps=24, active_fps=60)
    if case == "baseline":
        overlay._update_motion = lambda state: None  # type: ignore[method-assign]
    if case in ("explore_on", "moving"):
        overlay.set_movement(True)
    if case == "moving":
        model.set_movement("normal")

    wakeups, paints, steps = instrument(overlay, renderer)
    overlay.place(None)
    overlay.show()
    overlay.set_animating(True)
    moving: list[bool] = []
    loco = overlay.locomotion
    trips0 = loco.trips

    def helper() -> None:
        moving.append(loco.moving)
        if case == "moving" and not loco.moving and model.state is CharacterState.IDLE:
            model.preview(EXPLORE)
            overlay.sync()

    loop = QEventLoop()
    helper_timer = QTimer()
    helper_timer.setInterval(50)
    helper_timer.timeout.connect(helper)
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    c0, w0 = time.process_time(), time.monotonic()
    helper_timer.start()
    loop.exec()
    wall = time.monotonic() - w0
    cpu = (time.process_time() - c0) / wall * 100.0
    helper_timer.stop()
    overlay.shutdown()
    return {
        "case": case,
        "seconds": round(wall, 2),
        "cpu_pct": round(cpu, 3),
        "frames_per_s": round(wakeups["frame"] / wall, 2),
        "wakeups_per_hour": {k: round(v / wall * 3600.0) for k, v in wakeups.items()},
        "paint_p50_ms": p50_ms(paints),
        "step_p50_ms": p50_ms(steps),
        "step_p95_ms": p95_ms(steps),
        "trips": loco.trips - trips0,
        "moving_share": round(sum(moving) / len(moving), 3) if moving else 0.0,
        "rss_mb_end": round(rss_mb(), 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    QApplication.instance() or QApplication(sys.argv[:1])
    rss_start = round(rss_mb(), 1)
    runs: list[dict[str, Any]] = []
    for r in range(args.rounds):
        # Alternate the order, so a slow start or a warming cache favours no case.
        for case in CASES if r % 2 == 0 else tuple(reversed(CASES)):
            print(f"round {r + 1}/{args.rounds}: {case} ({args.seconds:g} s)", flush=True)
            runs.append(run_case(case, args.seconds, args.seed))
    summary: dict[str, Any] = {}
    for case in CASES:
        rs = [x for x in runs if x["case"] == case]
        summary[case] = {
            "cpu_pct_median": round(statistics.median(x["cpu_pct"] for x in rs), 3),
            "cpu_pct_all": [x["cpu_pct"] for x in rs],
            "frames_per_s_median": statistics.median(x["frames_per_s"] for x in rs),
            "frame_wakeups_per_hour_median": statistics.median(
                x["wakeups_per_hour"].get("frame", 0) for x in rs
            ),
            "deadline_wakeups_per_hour_median": statistics.median(
                x["wakeups_per_hour"].get("deadline", 0) for x in rs
            ),
            "paint_p50_ms_median": statistics.median(x["paint_p50_ms"] or 0.0 for x in rs),
            "step_p50_ms_median": statistics.median(x["step_p50_ms"] or 0.0 for x in rs),
            "trips": sum(x["trips"] for x in rs),
            "moving_share_median": statistics.median(x["moving_share"] for x in rs),
        }
    report = {
        "machine": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "qt_platform": QApplication.platformName(),
        },
        "seconds": args.seconds,
        "rounds": args.rounds,
        "seed": args.seed,
        "rss_mb_start": rss_start,
        "summary": summary,
        "runs": runs,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"phase5b-movement-benchmark-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps(summary, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
