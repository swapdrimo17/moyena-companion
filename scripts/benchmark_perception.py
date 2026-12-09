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
import logging
import os
import platform
import re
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


STALL_S = 0.25  # a UI stall worth locating in time


class MemorySampler:
    """Samples system paging counters every 2 s on a background thread, so a
    stall can be lined up with paging activity around it. macOS only (vm_stat);
    elsewhere it records nothing. If the whole process is frozen, this thread
    freezes too, and the next sample shows what happened during the gap."""

    def __init__(self, origin: float) -> None:
        self.origin = origin
        self.samples: list[dict[str, float]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="bench-memory", daemon=True)

    def _read(self) -> dict[str, float] | None:
        text = run(["vm_stat"]) if shutil.which("vm_stat") else ""
        if not text:
            return None
        page = re.search(r"page size of (\d+)", text)
        size = int(page.group(1)) if page else 16384
        out: dict[str, float] = {}
        for key, name in (
            ("Pages free", "free_mb"),
            ("Pageins", "pageins"),
            ("Swapins", "swapins"),
            ("Swapouts", "swapouts"),
            ("Decompressions", "decompressions"),
        ):
            m = re.search(rf"{key}:\s+(\d+)", text)
            if m:
                v = int(m.group(1))
                out[name] = round(v * size / 2**20, 1) if name == "free_mb" else v
        return out

    def _run(self) -> None:
        while not self._stop.is_set():
            data = self._read()
            if data is not None:
                self.samples.append({"at_s": round(time.monotonic() - self.origin, 2), **data})
            self._stop.wait(2.0)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(5.0)

    def around(self, at: float, span: float) -> dict[str, float] | None:
        """Counter increases from the last sample before ``at`` to the first
        sample after ``at + span``."""
        before = [x for x in self.samples if x["at_s"] <= at]
        after = [x for x in self.samples if x["at_s"] >= at + span]
        if not before or not after:
            return None
        a, b = before[-1], after[0]
        keys = ("pageins", "swapins", "swapouts", "decompressions")
        return {
            "window_s": round(b["at_s"] - a["at_s"], 2),
            **{f"{k}_delta": b[k] - a[k] for k in keys if k in a and k in b},
            "free_mb_after": b.get("free_mb", -1.0),
        }

    def rates(self) -> dict[str, float] | None:
        """Typical increase per 2 s sample, to judge whether a stall's window
        is unusual."""
        if len(self.samples) < 3:
            return None
        out: dict[str, float] = {}
        for k in ("pageins", "swapins", "decompressions"):
            pairs = zip(self.samples, self.samples[1:], strict=False)
            d = [b[k] - a[k] for a, b in pairs if k in a and k in b]
            if d:
                out[f"{k}_median_per_sample"] = float(np.median(d))
                out[f"{k}_max_per_sample"] = float(max(d))
        return out


class LagProbe:
    """UI responsiveness: a 10 ms timer on the UI thread records how late each
    tick fires. Lateness is time the event loop could not respond to input."""

    def __init__(self) -> None:
        self.lags: list[float] = []
        self.origin = time.monotonic()
        self.stalls: list[tuple[float, float]] = []  # (seconds since origin, lag)
        self._last = time.monotonic()
        self._timer = QTimer()
        self._timer.setInterval(10)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        now = time.monotonic()
        lag = max(0.0, now - self._last - 0.010)
        self.lags.append(lag)
        if lag > STALL_S:
            self.stalls.append((round(self._last - self.origin, 2), round(lag, 3)))
        self._last = now

    def start(self, origin: float | None = None) -> None:
        self.lags = []
        self.stalls = []
        self.origin = time.monotonic() if origin is None else origin
        self._last = time.monotonic()
        self._timer.start()

    def stop(self) -> dict[str, Any]:
        self._timer.stop()
        out: dict[str, Any] = dict(stats(self.lags))
        out["ticks"] = len(self.lags)
        out["over_50ms"] = sum(1 for v in self.lags if v > 0.05)
        out["stalls_over_250ms"] = [{"at_s": a, "lag_ms": round(g * 1000)} for a, g in self.stalls]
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
    ap.add_argument("--pauses", type=int, default=5, help="pause/resume releases to time")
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
    c0, w0 = time.process_time(), time.monotonic()
    probe.start(origin=w0)
    sampler = MemorySampler(w0)
    sampler.start()
    windows: dict[str, list[float]] = {}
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
            t_shot = time.monotonic()
            app.diagnostics.refresh()
            shot = args.out / f"{args.prefix}-diagnostics-{stamp}.png"
            app.diagnostics.grab().save(str(shot))
            t_lsof = time.monotonic()
            sockets = (
                run(["lsof", "-nP", "-a", "-i", "-p", str(os.getpid())])
                if shutil.which("lsof")
                else "lsof not available on this machine"
            )
            t_done = time.monotonic()
            # Logged so a stall can be checked against the script's own work.
            windows["screenshot"] = [round(t_shot - w0, 2), round(t_lsof - w0, 2)]
            windows["lsof"] = [round(t_lsof - w0, 2), round(t_done - w0, 2)]
        time.sleep(0.002)
    wall = time.monotonic() - w0
    active_cpu = (time.process_time() - c0) / wall * 100.0
    report["ui_lag_camera_on"] = probe.stop()
    sampler.stop()
    engine_stats = app.perception.stats()
    slow_inference = [
        {"at_s": round(o.timestamp - w0, 2), "inference_ms": round(o.inference_time * 1000)}
        for o in seen
        if o.inference_time is not None and o.inference_time > STALL_S
    ]
    stalls = []
    for ev in report["ui_lag_camera_on"]["stalls_over_250ms"]:
        at, span = ev["at_s"], ev["lag_ms"] / 1000
        overlaps = [k for k, (a, b) in windows.items() if a <= at + span and b >= at]
        paging = sampler.around(at, span)
        stalls.append({**ev, "script_work_overlapping": overlaps, "paging": paging})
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
        "ui_stalls": stalls,
        "slow_inference_over_250ms": slow_inference,
        "script_work_windows_s": windows,
        "paging_typical": sampler.rates(),
        "paging_samples": len(sampler.samples),
        "network_sockets_lsof": sockets.strip() or "none",
        "diagnostics_png": str(shot) if shot else None,
    }
    if app.diagnostics is not None:
        app.diagnostics.close()

    def released() -> bool:
        p = app.perception
        return p.camera_state is CameraState.DISABLED and p.release_confirmed

    print(f"paused x{args.pauses}", flush=True)
    exits: list[str] = []

    class _Exits(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            msg = record.getMessage()
            if msg.startswith("Worker "):
                exits.append(msg)

    engine_log = logging.getLogger("moyena.perception.engine")
    handler = _Exits(logging.INFO)
    engine_log.addHandler(handler)
    if engine_log.getEffectiveLevel() > logging.INFO:
        engine_log.setLevel(logging.INFO)
    pause_runs: list[dict[str, Any]] = []
    for i in range(args.pauses):
        app.toggle_paused()
        t = time.monotonic()
        ok_release = pump_until(released, 10.0)
        worker_exits, exits[:] = list(exits), []
        pause_runs.append(
            {
                "worker_exits": worker_exits,
                "camera_released": ok_release,
                "release_s": round(time.monotonic() - t, 3),
                "last_stop_ms": app.perception.last_stop_ms,
                "threads": perception_threads(),
            }
        )
        cpu = cpu_phase(args.idle) if i == 0 else None
        if cpu is not None:
            pause_runs[-1]["cpu_pct"] = cpu
        app.toggle_paused()
        pump_until(lambda: app.perception.camera_state is CameraState.ACTIVE, 20.0)
        pump(3.0)  # let it process a few frames, as after the active phase
    engine_log.removeHandler(handler)
    report["paused"] = {
        "runs": pause_runs,
        "release_s": stats([float(r["release_s"]) for r in pause_runs]),
        "all_released": all(r["camera_released"] for r in pause_runs),
    }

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
