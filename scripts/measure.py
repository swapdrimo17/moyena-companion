"""Measure Moyena's startup, CPU, memory and shutdown on the current machine.

Usage:  uv run python scripts/measure.py [--seconds 30] [--runs 5] [--out measurements]

Uses only the standard library. Two parts:

1. Startup/shutdown: launches ``python -m moyena`` as a child process several
   times, timing spawn -> first event-loop turn (log line), then SIGTERM -> exit.
2. Steady state: runs Moyena in-process and measures CPU time
   (``time.process_time``), resident memory (``ps -o rss``) and paint count in
   four phases: idle, active (clicked every second), paused, hidden.

It also saves PNG renders of each character pose using the window's own pixels
(``QWidget.grab``), which needs no screen-recording permission.
A visible Moyena window appears on screen while this runs.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import PySide6
from PySide6.QtCore import QEvent, QObject, QTimer

from moyena.app import MoyenaApp, create_qt_app
from moyena.core.events import CharacterState


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # ru_maxrss is bytes on macOS, kilobytes on Linux.
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def rss_mb(pid: int) -> float:
    out = run(["ps", "-o", "rss=", "-p", str(pid)])
    return int(out.stdout.strip() or 0) / 1024.0


def children(pid: int) -> list[str]:
    out = run(["pgrep", "-P", str(pid)])
    return out.stdout.split()


def measure_startup(runs: int, tmp: Path) -> list[dict[str, Any]]:
    results = []
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    for i in range(runs):
        cfg = tmp / f"startup-{i}.toml"
        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [sys.executable, "-m", "moyena", "--no-log-file", "--config", str(cfg)],
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert proc.stderr is not None
        startup_ms = None
        in_app_ms = None
        for line in proc.stderr:
            if "Startup took" in line:
                startup_ms = (time.perf_counter() - t0) * 1000
                in_app_ms = float(line.rsplit("took", 1)[1].split()[0])
                break
        time.sleep(1.0)
        rss = rss_mb(proc.pid)
        kids = children(proc.pid)
        t1 = time.perf_counter()
        proc.send_signal(signal.SIGTERM)
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = None
        shutdown_ms = (time.perf_counter() - t1) * 1000
        rest = proc.stderr.read()
        still_running = run(["ps", "-p", str(proc.pid)]).returncode == 0
        results.append(
            {
                "run": i + 1,
                "spawn_to_ready_ms": round(startup_ms, 1) if startup_ms else None,
                "in_app_startup_ms": in_app_ms,
                "rss_after_1s_mb": round(rss, 1),
                "child_processes": len(kids),
                "sigterm_exit_code": code,
                "shutdown_ms": round(shutdown_ms, 1),
                "process_gone": not still_running,
                "config_saved": cfg.exists(),
                "clean_log": "Shutdown complete" in rest,
            }
        )
    return results


def measure_steady(  # noqa: PLR0915 - one linear measurement script
    seconds: float, warmup: float, out: Path, tmp: Path
) -> dict[str, Any]:
    qt = create_qt_app([])
    app = MoyenaApp(qt, tmp / "steady.toml", reset_position=True)

    class PaintCounter(QObject):
        count = 0

        def eventFilter(self, _obj: QObject, ev: QEvent) -> bool:  # noqa: N802
            if ev.type() == QEvent.Type.Paint:
                PaintCounter.count += 1
            return False

    counter = PaintCounter()
    app.overlay.installEventFilter(counter)
    clicker = QTimer()
    clicker.setInterval(1000)
    clicker.timeout.connect(app.overlay.clicked.emit)

    def enter_idle() -> None:
        pass

    def enter_active() -> None:
        app.overlay.clicked.emit()
        clicker.start()

    def enter_paused() -> None:
        clicker.stop()
        app.toggle_paused()

    def enter_hidden() -> None:
        app.toggle_paused()
        app.lifecycle.set_visible(False)

    phases: list[tuple[str, Callable[[], None]]] = [
        ("idle", enter_idle),
        ("active", enter_active),
        ("paused", enter_paused),
        ("hidden", enter_hidden),
    ]
    results: dict[str, Any] = {}
    state: dict[str, Any] = {}

    def snapshot() -> tuple[float, float, int, int]:
        return (
            time.monotonic(),
            time.process_time(),
            PaintCounter.count,
            app.overlay.frame_ticks,
        )

    def exposed() -> bool:
        handle = app.overlay.windowHandle()
        return bool(handle is not None and handle.isExposed())

    def begin(i: int) -> None:
        if i > 0:
            name = phases[i - 1][0]
            w0, c0, p0, f0 = state["start"]
            w1, c1, p1, f1 = snapshot()
            results[name] = {
                "duration_s": round(w1 - w0, 2),
                "cpu_percent_one_core": round(100 * (c1 - c0) / (w1 - w0), 2),
                "paints_per_s": round((p1 - p0) / (w1 - w0), 1),
                "frame_timer_ticks_per_s": round((f1 - f0) / (w1 - w0), 1),
                "window_exposed_at_start": state["exposed"],
                "window_exposed_at_end": exposed(),
                "rss_mb_end": round(rss_mb(os.getpid()), 1),
                "peak_rss_mb_so_far": round(peak_rss_mb(), 1),
            }
        if i == len(phases):
            qt.quit()
            return
        phases[i][1]()
        state["start"] = snapshot()
        state["exposed"] = exposed()
        QTimer.singleShot(int(seconds * 1000), lambda: begin(i + 1))

    def save_renders() -> None:
        out.mkdir(parents=True, exist_ok=True)
        app.overlay.grab().save(str(out / "pose-idle.png"))
        app.model._reaction_started = time.monotonic() - 0.25 * app.model._reaction_duration
        app.model._state = CharacterState.REACTING
        app.overlay.grab().save(str(out / "pose-reacting.png"))
        app.model._state = CharacterState.DRAGGING
        app.overlay.grab().save(str(out / "pose-dragging.png"))
        app.model._state = CharacterState.SLEEPING
        app.overlay.grab().save(str(out / "pose-sleeping.png"))
        app.model._state = CharacterState.IDLE
        app.model._reaction_started = None
        results["device_pixel_ratio"] = app.overlay.devicePixelRatioF()

    app.start()
    QTimer.singleShot(500, save_renders)
    QTimer.singleShot(int(warmup * 1000), lambda: begin(0))
    qt.exec()
    app.lifecycle.stop()
    results["notes"] = (
        "rss_mb_end: resident set from ps at phase end (macOS excludes compressed pages). "
        "peak_rss_mb_so_far: getrusage ru_maxrss of this process."
    )
    return results


def system_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
    }
    if sys.platform == "darwin":
        for key, cmd in {
            "macos": ["sw_vers", "-productVersion"],
            "cpu": ["sysctl", "-n", "machdep.cpu.brand_string"],
            "model": ["sysctl", "-n", "hw.model"],
            "memory_bytes": ["sysctl", "-n", "hw.memsize"],
            "cores": ["sysctl", "-n", "hw.ncpu"],
        }.items():
            info[key] = run(cmd).stdout.strip()
    info["pyside6"] = PySide6.__version__
    return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30.0, help="length of each phase")
    ap.add_argument("--warmup", type=float, default=5.0)
    ap.add_argument("--runs", type=int, default=5, help="startup/shutdown runs")
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        report = {
            "measured_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
            "system": system_info(),
            "method": {
                "phase_seconds": args.seconds,
                "warmup_seconds": args.warmup,
                "startup_runs": args.runs,
            },
            "startup_shutdown": measure_startup(args.runs, tmp),
            "steady_state": measure_steady(args.seconds, args.warmup, args.out, tmp),
        }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
