"""Measure what the character costs: CPU, memory, frame timing, responsiveness.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/benchmark_character.py
            [--seconds 25] [--out measurements] [--prefix phase4]

Runs the real Moyena app with the camera OFF (a camera factory that refuses
to open is installed, so it cannot start by accident) and a throwaway config
in a temporary directory, then measures, phase by phase:

  idle       visible and resting (Phase 4: ambient behaviours run here)
  animation  click reactions and greetings triggered through the model
  paused     app paused: the overlay frame timer must be stopped
  hidden     app hidden: the overlay frame timer must be stopped

With ``--movement`` (Phase 5B) two more phases follow, after the four above,
so those stay comparable with earlier runs (movement is off in them, as it is
by default):

  explore_on movement switched to "Explore a Little" and left alone: the
             ambient selector may or may not choose a trip in the window
  moving     an exploration is started (developer preview) whenever none is
             running, so the window is moving nearly all the time: the cost
             of moving, per second of movement

Each phase runs the real Qt event loop (no busy polling). Per phase: CPU
(process CPU time / wall time, percent of one core), RSS, UI
responsiveness (``LagProbe`` from benchmark_perception: how late a 10 ms
timer fires; it costs a little CPU itself, so --no-lag-probe gives the
cleaner CPU figure), overlay frame timing (intervals between frame-timer callbacks,
their lateness against the interval the timer was set to, and the renderer's
paint time), whether the frame timer ran, and character
state transitions (counted from ``CharacterStateChanged``, also per hour),
and timer wake-ups per hour: the overlay's single-shot deadline timer (the
model's next deadline: end of a reaction, or of an ambient clip in Phase 4),
its frame timer and, if present, its settle timer.
System memory totals come from scripts/sysmem.py (macOS; empty elsewhere).

Phase 4 additions are read only if present (getattr-guarded), so the same
script gives the Phase 3 baseline: ``model.snapshot()``, ``model.ambient`` and
its stats or snapshot, and the ambient selection latency and clip count from
``model.snapshot().ambient`` (per phase). Saves measurements/<prefix>-character-benchmark-*.json.
Nothing about the user is recorded.
"""

from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import platform
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np
from benchmark_perception import LagProbe, peak_rss_mb, pump, rss_mb
from PySide6.QtCore import QEventLoop, QTimer
from sysmem import snapshot as memory_snapshot

from moyena.app import MoyenaApp, create_qt_app
from moyena.core.events import CharacterState, CharacterStateChanged

SELECTION_METHODS = ("select", "select_next", "choose", "next_behaviour", "pick")


def refuse_camera() -> Any:
    raise RuntimeError("benchmark_character never uses the camera")


def jsonable(value: Any) -> Any:
    """Best-effort conversion of optional Phase 4 diagnostics to JSON."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return jsonable(dataclasses.asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [jsonable(v) for v in value]
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return repr(value)


def ms_stats(values: list[float], expected_ms: float | None = None) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    arr = np.array(values) * 1000.0
    out: dict[str, Any] = {
        "n": len(values),
        "mean_ms": round(float(arr.mean()), 3),
        "std_ms": round(float(arr.std()), 3),
        "p50_ms": round(float(np.percentile(arr, 50)), 3),
        "p95_ms": round(float(np.percentile(arr, 95)), 3),
        "max_ms": round(float(arr.max()), 3),
    }
    if expected_ms is not None:
        out["expected_ms"] = round(expected_ms, 2)
        out["late_over_1_5x"] = int((arr > 1.5 * expected_ms).sum())
    return out


class Instruments:
    """Wraps the overlay frame callback and the renderer's paint call on this
    app instance only, and records character state transitions."""

    def __init__(self, app: MoyenaApp) -> None:
        self.app = app
        self.frame_times: list[float] = []
        self.frame_intervals_ms: list[int] = []  # the timer's interval at each frame
        self.paint_seconds: list[float] = []
        self.selection_seconds: list[float] = []
        self.transitions: list[tuple[float, str, str, str]] = []
        self.frame_wrapped = False
        self.selection_method: str | None = None
        self.wakeups: Counter[str] = Counter()  # timeouts per overlay timer
        app.bus.subscribe(CharacterStateChanged, self._on_transition)
        self._wrap_frames()
        self._wrap_paint()
        self._wrap_selection()
        self._count_timers()

    def _count_timers(self) -> None:
        """Count timeouts of the overlay's timers (an extra slot; the
        overlay's own slots are untouched)."""
        overlay = self.app.overlay
        for name in ("_deadline_timer", "_frame_timer", "_settle_timer"):
            timer = getattr(overlay, name, None)
            if timer is None:
                continue
            key = name.strip("_").removesuffix("_timer")
            self.wakeups[key] = 0
            timer.timeout.connect(lambda key=key: self.wakeups.update((key,)))

    def _on_transition(self, e: CharacterStateChanged) -> None:
        cause = getattr(e, "cause", None)
        self.transitions.append(
            (
                time.monotonic(),
                e.previous.value,
                e.current.value,
                getattr(cause, "value", "n/a"),
            )
        )

    def _wrap_frames(self) -> None:
        overlay = self.app.overlay
        timer = getattr(overlay, "_frame_timer", None)
        on_frame = getattr(overlay, "_on_frame", None)
        if timer is None or on_frame is None:
            return

        def frame() -> None:
            self.frame_times.append(time.perf_counter())
            self.frame_intervals_ms.append(timer.interval())
            on_frame()

        timer.timeout.disconnect()
        timer.timeout.connect(frame)
        self.frame_wrapped = True

    def _wrap_paint(self) -> None:
        renderer = self.app.renderer
        paint = renderer.paint

        def timed(*a: Any, **k: Any) -> Any:
            t0 = time.perf_counter()
            try:
                return paint(*a, **k)
            finally:
                self.paint_seconds.append(time.perf_counter() - t0)

        renderer.paint = timed  # type: ignore[method-assign]

    def _wrap_selection(self) -> None:
        ambient = getattr(self.app.model, "ambient", None)
        if ambient is None:
            return
        for name in SELECTION_METHODS:
            fn = getattr(ambient, name, None)
            if not callable(fn):
                continue

            def timed(*a: Any, _fn: Callable[..., Any] = fn, **k: Any) -> Any:
                t0 = time.perf_counter()
                try:
                    return _fn(*a, **k)
                finally:
                    self.selection_seconds.append(time.perf_counter() - t0)

            try:
                setattr(ambient, name, timed)
            except (AttributeError, TypeError):
                continue
            self.selection_method = name
            return

    def mark(self) -> tuple[int, int, int, int]:
        return (
            len(self.frame_times),
            len(self.paint_seconds),
            len(self.transitions),
            len(self.selection_seconds),
        )


def optional_character_stats(app: MoyenaApp) -> dict[str, Any]:
    """Phase 4 diagnostics if the character model offers them."""
    out: dict[str, Any] = {}
    model = app.model
    for name in ("snapshot", "diagnostics"):
        fn = getattr(model, name, None)
        if callable(fn):
            try:
                out[f"model.{name}"] = jsonable(fn())
            except Exception as exc:  # diagnostics only
                out[f"model.{name}"] = f"failed: {exc!r}"
    ambient = getattr(model, "ambient", None)
    if ambient is not None:
        out["ambient_type"] = type(ambient).__name__
        for name in ("stats", "snapshot", "selection_stats", "selection_latency"):
            value = getattr(ambient, name, None)
            try:
                value = value() if callable(value) else value
            except Exception as exc:  # diagnostics only
                value = f"failed: {exc!r}"
            if value is not None:
                out[f"ambient.{name}"] = jsonable(value)
    policy = app.state.engine.policy
    ledger = getattr(policy, "interactions", None)
    if ledger is not None and callable(getattr(ledger, "snapshot", None)):
        snap = ledger.snapshot()
        out["interactions"] = {
            "delivery": snap.delivery,
            "totals": snap.totals,
            "ignored": snap.ignored,
        }
    return out


def ambient_counters(app: MoyenaApp) -> tuple[int, float, float] | None:
    """(selections, total us, max us) from the Phase 4 ambient director."""
    snapshot = getattr(app.model, "snapshot", None)
    ambient = getattr(snapshot(), "ambient", None) if callable(snapshot) else None
    latency = getattr(ambient, "latency", None)
    if latency is None:
        return None
    return latency.count, latency.total_us, latency.max_us


def phase(
    app: MoyenaApp,
    inst: Instruments,
    seconds: float,
    *,
    expected_frame_ms: float,
    action: Callable[[float], None] | None = None,
    lag_probe: bool = True,
) -> dict[str, Any]:
    """Run the real Qt event loop for ``seconds`` (no busy polling, so the CPU
    figure is the app's, plus a 10 Hz sampler and the optional 100 Hz lag
    probe); ``action(elapsed)`` runs every 50 ms."""
    probe = LagProbe() if lag_probe else None
    f0, p0, t0, s0 = inst.mark()
    ticks0 = app.overlay.frame_ticks
    wake0 = Counter(inst.wakeups)
    amb0 = ambient_counters(app)
    timer_samples: list[bool] = []
    rss: list[float] = []
    loop = QEventLoop()
    w0 = time.monotonic()

    def sample() -> None:
        timer_samples.append(app.overlay.frame_timer_active)
        if len(timer_samples) % 50 == 1:  # every 5 s
            rss.append(round(rss_mb(), 1))

    sampler = QTimer()
    sampler.setInterval(100)
    sampler.timeout.connect(sample)
    actor = QTimer()
    actor.setInterval(50)
    if action is not None:
        actor.timeout.connect(lambda: action(time.monotonic() - w0))
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    if probe is not None:
        probe.start()
    c0, w0 = time.process_time(), time.monotonic()
    sampler.start()
    if action is not None:
        actor.start()
    loop.exec()
    wall = time.monotonic() - w0
    cpu = (time.process_time() - c0) / wall * 100.0
    sampler.stop()
    actor.stop()
    out: dict[str, Any] = {"seconds": round(wall, 1), "cpu_pct": round(cpu, 2), "rss_mb": rss}
    if probe is not None:
        lag = probe.stop()
        out["ui_lag"] = {k: v for k, v in lag.items() if k != "stalls_over_250ms"} | {
            "stalls_over_250ms": len(lag["stalls_over_250ms"])
        }
    frames = inst.frame_times[f0:]
    scheduled = inst.frame_intervals_ms[f0:]
    # Lateness against the interval the timer was actually set to, for frames
    # whose predecessor ran at the same interval (a state change restarts the
    # timer at a new rate, which is not jitter).
    lateness = [
        (b - a) - scheduled[i + 1] / 1000.0
        for i, (a, b) in enumerate(itertools.pairwise(frames))
        if scheduled[i] == scheduled[i + 1]
    ]
    n_frames = len(frames) if inst.frame_wrapped else app.overlay.frame_ticks - ticks0
    transitions = inst.transitions[t0:]
    out |= {
        "frames": n_frames,
        "fps": round(n_frames / wall, 2),
        "frame_interval": ms_stats(list(np.diff(frames)), expected_frame_ms)
        if len(frames) > 1
        else {"n": 0},
        "frame_lateness": ms_stats(lateness),
        "frame_timer_intervals_ms": dict(Counter(str(v) for v in scheduled)),
        "paint": ms_stats(inst.paint_seconds[p0:]),
        "frame_timer_active_share": round(
            sum(timer_samples) / len(timer_samples) if timer_samples else 0.0, 3
        ),
        "frame_timer_active_at_end": app.overlay.frame_timer_active,
        "state_transitions": len(transitions),
        "state_transitions_per_hour": round(len(transitions) / wall * 3600.0, 1),
        "transition_kinds": dict(Counter(f"{a}->{b}" for _, a, b, _ in transitions)),
        "exit_causes": dict(Counter(c for *_, c in transitions)),
        "selection": ms_stats(inst.selection_seconds[s0:]),
        "character_state_at_end": app.model.state.value,
    }
    woke = {k: inst.wakeups[k] - wake0.get(k, 0) for k in inst.wakeups}
    out["timer_wakeups"] = woke
    out["timer_wakeups_per_hour"] = {k: round(v / wall * 3600.0) for k, v in woke.items()}
    amb1 = ambient_counters(app)
    if amb0 is not None and amb1 is not None:
        n = amb1[0] - amb0[0]
        out["ambient"] = {
            "clips": n,
            "clips_per_hour": round(n / wall * 3600.0, 1),
            "selection_mean_us": round((amb1[1] - amb0[1]) / n, 1) if n else None,
            "selection_max_us_so_far": round(amb1[2], 1),
        }
    return out


def movement_phases(
    app: MoyenaApp, inst: Instruments, seconds: float, active_ms: float, probe: bool
) -> dict[str, Any]:
    """Phase 5B: movement on but left alone, then moving nearly all the time."""
    out: dict[str, Any] = {}
    overlay = app.overlay
    loco = overlay.locomotion
    print(f"explore_on: {seconds:g} s with movement on, left alone", flush=True)
    app.set_movement_mode("explore")
    trips0 = loco.trips
    out["explore_on"] = phase(app, inst, seconds, expected_frame_ms=active_ms, lag_probe=probe)
    out["explore_on"]["trips"] = loco.trips - trips0

    print(f"moving: {seconds:g} s of back-to-back explorations", flush=True)
    moving_samples: list[bool] = []
    trips0 = loco.trips

    def keep_moving(_elapsed: float) -> None:
        moving_samples.append(loco.moving)
        if not loco.moving and app.model.state is CharacterState.IDLE:
            app.model.preview("explore")
            overlay.sync()

    out["moving"] = phase(
        app, inst, seconds, expected_frame_ms=active_ms, action=keep_moving, lag_probe=probe
    )
    out["moving"]["trips"] = loco.trips - trips0
    out["moving"]["moving_share"] = round(
        sum(moving_samples) / len(moving_samples) if moving_samples else 0.0, 3
    )
    app.set_movement_mode("stationary")
    pump(2.0)
    return out


def main() -> int:  # noqa: PLR0915 (one linear measurement script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=25.0, help="length of each phase")
    ap.add_argument("--warmup", type=float, default=3.0)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    ap.add_argument("--prefix", default="phase4")
    ap.add_argument(
        "--movement",
        action="store_true",
        help="Phase 5B: add the explore_on and moving phases",
    )
    ap.add_argument(
        "--no-lag-probe",
        action="store_true",
        help="leave out the 100 Hz responsiveness probe (cleaner CPU figures)",
    )
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")

    with tempfile.TemporaryDirectory(prefix="moyena-charbench-") as cfg_dir:
        qt = create_qt_app([])
        app = MoyenaApp(
            qt, Path(cfg_dir) / "config.toml", diagnostics=False, camera_factory=refuse_camera
        )
        inst = Instruments(app)
        cfg = app.config
        idle_ms, active_ms = 1000.0 / cfg.idle_fps, 1000.0 / cfg.active_fps
        report: dict[str, Any] = {
            "machine": {
                "platform": platform.platform(),
                "machine": platform.machine(),
                "python": platform.python_version(),
                "qt_platform": qt.platformName(),
            },
            "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "config": {
                "idle_fps": cfg.idle_fps,
                "active_fps": cfg.active_fps,
                "reaction_seconds": cfg.reaction_seconds,
            },
            "instrumented": {
                "lag_probe": not args.no_lag_probe,
                "frame_callback": inst.frame_wrapped,
                "selection_method": inst.selection_method,
            },
            "system_memory": {"start": memory_snapshot()},
        }
        app.start()
        pump(args.warmup)
        report["rss_after_start_mb"] = round(rss_mb(), 1)

        print(f"idle: {args.seconds:g} s visible and resting", flush=True)
        probe = not args.no_lag_probe
        report["idle"] = phase(app, inst, args.seconds, expected_frame_ms=idle_ms, lag_probe=probe)

        print(f"animation: {args.seconds:g} s of triggered reactions", flush=True)
        triggered: Counter[str] = Counter()
        last = [-10.0]

        def animate(elapsed: float) -> None:
            m = app.model
            if m.state is CharacterState.IDLE and elapsed - last[0] >= 0.3:
                # Mostly click reactions, a greeting every fourth time.
                if sum(triggered.values()) % 4 == 3 and m.greet():
                    triggered["greet"] += 1
                elif m.click():
                    triggered["click"] += 1
                app.overlay.sync()
                last[0] = elapsed

        report["animation"] = phase(
            app, inst, args.seconds, expected_frame_ms=active_ms, action=animate, lag_probe=probe
        )
        report["animation"]["triggered"] = dict(triggered)
        pump(2.0)  # let the last reaction finish

        print(f"paused: {args.seconds:g} s", flush=True)
        app.toggle_paused()
        report["paused"] = phase(
            app, inst, args.seconds, expected_frame_ms=idle_ms, lag_probe=probe
        )
        app.toggle_paused()
        pump(1.0)

        print(f"hidden: {args.seconds:g} s", flush=True)
        app.lifecycle.set_visible(False)
        report["hidden"] = phase(
            app, inst, args.seconds, expected_frame_ms=idle_ms, lag_probe=probe
        )
        app.lifecycle.set_visible(True)
        pump(1.0)

        if args.movement:
            report |= movement_phases(app, inst, args.seconds, active_ms, probe)

        report["camera"] = {
            "enabled": app.perception.enabled,
            "state": app.perception.camera_state.value,
        }
        report["phase4_optional"] = optional_character_stats(app)
        report["frame_timer_stopped_when"] = {
            "paused": report["paused"]["frame_timer_active_share"] == 0.0,
            "hidden": report["hidden"]["frame_timer_active_share"] == 0.0,
        }
        total = sum(report[p]["seconds"] for p in ("idle", "animation", "paused", "hidden"))
        report["state_transitions_per_hour_overall"] = round(
            len(inst.transitions) / total * 3600.0, 1
        )
        app.lifecycle.stop()
        report["peak_rss_mb"] = round(peak_rss_mb(), 1)
        report["system_memory"]["end"] = memory_snapshot()

    path = args.out / f"{args.prefix}-character-benchmark-{stamp}.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
