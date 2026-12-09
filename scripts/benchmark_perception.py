"""Measure perception performance and resource use with the real camera.

Usage:  uv run python scripts/benchmark_perception.py [--active 60] [--idle 20]
                                                     [--cycles 10] [--out measurements]

Needs the model (scripts/fetch_model.py) and camera permission for the app that
launches it (for example Terminal). Sit in front of the camera during the
active phase if you want VALID observations; the script reports what it saw
either way and does not assume anything about the scene.

Phases, in order:
  baseline  camera off (Phase 1 behaviour)
  active    camera on; observations, latency, CPU, memory over time
  paused    app paused: the camera must be released
  hidden    app hidden: the camera must be released
  cycles    camera turned on and off repeatedly: start-up and stop times
  shutdown  full app shutdown time

CPU is process CPU time divided by wall time (percent of one core). Memory is
``ps`` RSS sampled every 5 s plus the ``getrusage`` peak. The script also lists
the process's network sockets during the active phase (``lsof -i``) to check
that inference makes no network connections, and saves a PNG of the
diagnostics panel (numbers only; the panel never shows camera images).
Nothing is recorded from the camera.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QCoreApplication, QTimer
from sysmem import snapshot as memory_snapshot

from moyena.app import MoyenaApp, create_qt_app
from moyena.perception.events import PerceptionObservation
from moyena.perception.schema import CameraState


def run(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout


def rss_mb() -> float:
    return int(run(["ps", "-o", "rss=", "-p", str(os.getpid())]).strip() or 0) / 1024.0


def peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def pump(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.002)


def pump_until(cond: Any, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        QCoreApplication.processEvents()
        if cond():
            return True
        time.sleep(0.002)
    return False


class LagProbe:
    """UI responsiveness: a 10 ms timer on the UI thread records how late each
    tick fires. Lateness is time the event loop could not respond to input."""

    def __init__(self) -> None:
        self.lags: list[float] = []
        self._last = time.monotonic()
        self._timer = QTimer()
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        now = time.monotonic()
        self.lags.append(max(0.0, now - self._last - 0.010))
        self._last = now

    def start(self) -> None:
        self.lags = []
        self._last = time.monotonic()
        self._timer.start()

    def stop(self) -> dict[str, float | None]:
        self._timer.stop()
        out = stats(self.lags)
        out["ticks"] = len(self.lags)
        out["over_50ms"] = sum(1 for v in self.lags if v > 0.05)
        return out


def perception_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("moyena-")]


def stats(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"mean_ms": None, "p95_ms": None, "max_ms": None}
    arr = np.array(values) * 1000.0
    return {
        "mean_ms": round(float(arr.mean()), 2),
        "p95_ms": round(float(np.percentile(arr, 95)), 2),
        "max_ms": round(float(arr.max()), 2),
    }


def cpu_phase(seconds: float) -> float:
    c0, w0 = time.process_time(), time.monotonic()
    pump(seconds)
    return round((time.process_time() - c0) / (time.monotonic() - w0) * 100.0, 2)


def main() -> int:  # noqa: PLR0915 (one linear measurement script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--active", type=float, default=60.0, help="seconds with camera on")
    ap.add_argument("--idle", type=float, default=20.0, help="seconds per idle phase")
    ap.add_argument("--cycles", type=int, default=10)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    ap.add_argument("--prefix", default="phase31")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")

    cfg_dir = Path(tempfile.mkdtemp(prefix="moyena-bench-"))
    app = MoyenaApp(create_qt_app([]), cfg_dir / "config.toml", diagnostics=True)
    memory_at_start = memory_snapshot()
    report: dict[str, Any] = {
        "machine": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    seen: list[PerceptionObservation] = []
    app.bus.subscribe(PerceptionObservation, seen.append)
    app.start()
    pump(3.0)

    print("baseline: camera off", flush=True)
    probe = LagProbe()
    probe.start()
    report["baseline_cpu_pct"] = cpu_phase(args.idle)
    report["ui_lag_camera_off"] = probe.stop()
    report["baseline_rss_mb"] = rss_mb()

    print(f"active: camera on for {args.active:.0f} s", flush=True)
    t_enable = time.monotonic()
    app.perception.set_enabled(True)
    ok = pump_until(lambda: app.perception.camera_state is CameraState.ACTIVE, 20.0)
    report["camera_active"] = ok
    report["camera_detail"] = app.perception.camera_detail
    report["enable_to_active_s"] = round(time.monotonic() - t_enable, 3) if ok else None
    report["camera_open_to_first_frame_s"] = app.perception.last_init_seconds
    if not ok:
        print(f"camera did not become active: {app.perception.camera_state}", flush=True)
    app.show_diagnostics()
    seen.clear()
    memory: list[tuple[float, float]] = []
    sockets = ""
    probe.start()
    c0, w0 = time.process_time(), time.monotonic()
    next_sample = w0
    screenshot_at = w0 + min(20.0, args.active / 2)
    shot = None
    while time.monotonic() - w0 < args.active:
        QCoreApplication.processEvents()
        now = time.monotonic()
        if now >= next_sample:
            memory.append((round(now - w0, 1), round(rss_mb(), 1)))
            next_sample += 5.0
        if shot is None and now >= screenshot_at and app.diagnostics is not None:
            app.diagnostics.refresh()
            shot = args.out / f"{args.prefix}-diagnostics-{stamp}.png"
            app.diagnostics.grab().save(str(shot))
            sockets = (
                run(["lsof", "-nP", "-a", "-i", "-p", str(os.getpid())])
                if shutil.which("lsof")
                else "lsof not available on this machine"
            )
        time.sleep(0.002)
    wall = time.monotonic() - w0
    active_cpu = (time.process_time() - c0) / wall * 100.0
    report["ui_lag_camera_on"] = probe.stop()
    engine_stats = app.perception.stats()
    statuses = Counter(o.status.value for o in seen)
    valid = [o for o in seen if o.is_valid]
    processed = [o for o in seen if o.inference_time is not None]
    report["active"] = {
        "seconds": round(wall, 1),
        "cpu_pct": round(active_cpu, 2),
        "observations": len(seen),
        "status_counts": dict(statuses),
        "updates_per_s": round(len(processed) / wall, 2),
        "valid_per_s": round(len(valid) / wall, 2),
        "inference": stats([o.inference_time for o in processed if o.inference_time]),
        "capture_to_result": stats([o.latency for o in processed if o.latency]),
        "frames": None
        if engine_stats is None
        else {
            "captured": engine_stats.frames_captured,
            "processed": engine_stats.frames_processed,
            "dropped": engine_stats.frames_dropped,
            "read_failures": engine_stats.read_failures,
            "reconnects": engine_stats.reconnects,
        },
        "rss_mb_over_time": memory,
        "network_sockets_lsof": sockets.strip() or "none",
        "diagnostics_png": str(shot) if shot else None,
    }
    if app.diagnostics is not None:
        app.diagnostics.close()

    def released() -> bool:
        p = app.perception
        return p.camera_state is CameraState.DISABLED and p.release_confirmed

    print("paused", flush=True)
    app.toggle_paused()
    t = time.monotonic()
    report["paused"] = {
        "camera_released": pump_until(released, 5.0),
        "release_s": round(time.monotonic() - t, 3),
        "threads": perception_threads(),
        "cpu_pct": cpu_phase(args.idle),
    }
    app.toggle_paused()
    pump_until(lambda: app.perception.camera_state is CameraState.ACTIVE, 20.0)

    print("hidden", flush=True)
    app.lifecycle.set_visible(False)
    t = time.monotonic()
    report["hidden"] = {
        "camera_released": pump_until(released, 5.0),
        "release_s": round(time.monotonic() - t, 3),
        "threads": perception_threads(),
        "cpu_pct": cpu_phase(args.idle),
    }
    app.lifecycle.set_visible(True)
    pump(1.0)

    print(f"cycles: {args.cycles} on/off", flush=True)
    app.perception.set_enabled(False)
    pump_until(released, 5.0)
    threads_before = threading.active_count()
    starts: list[float] = []
    stops: list[float] = []  # time set_enabled(False) blocks the UI thread
    releases: list[float] = []  # time until the camera is confirmed released
    probe.start()
    for _ in range(args.cycles):
        t = time.monotonic()
        app.perception.set_enabled(True)
        if pump_until(lambda: app.perception.camera_state is CameraState.ACTIVE, 20.0):
            starts.append(time.monotonic() - t)
        pump(1.0)
        t = time.monotonic()
        app.perception.set_enabled(False)
        stops.append(time.monotonic() - t)
        if pump_until(released, 5.0):
            releases.append(time.monotonic() - t)
    report["cycles"] = {
        "ui_lag_during_cycles": probe.stop(),
        "release_confirmed": app.perception.release_confirmed,
        "count": args.cycles,
        "reached_active": len(starts),
        "enable_to_active": stats(starts),
        "disable_call_blocks_ui": stats(stops),
        "disable_to_confirmed_release": stats(releases),
        "released": len(releases),
        "threads_before": threads_before,
        "threads_after": threading.active_count(),
        "perception_threads_after": perception_threads(),
    }

    print("shutdown", flush=True)
    app.perception.set_enabled(True)
    pump_until(lambda: app.perception.camera_state is CameraState.ACTIVE, 20.0)
    t = time.monotonic()
    app.lifecycle.stop()
    report["shutdown"] = {
        "seconds": round(time.monotonic() - t, 3),
        "perception_threads_after": perception_threads(),
    }
    report["peak_rss_mb"] = round(peak_rss_mb(), 1)
    path = args.out / f"{args.prefix}-benchmark-{stamp}.json"
    report["system_memory"] = {"start": memory_at_start, "end": memory_snapshot()}
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
