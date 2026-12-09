"""Phase 3.1, item 6: cost of each model processing rate on the real camera.

Usage:  uv run python scripts/benchmark_fps.py [--seconds 40] [--rates 0,5,10,15,20,30]

Sit in front of the camera, looking at the screen, for the whole run (about
5 minutes with the defaults). The camera is switched on by this script only
because you started it; the app itself never turns the camera on.

For each rate the camera keeps capturing at its own rate (30 fps on the M3
FaceTime camera) and the model runs on at most ``rate`` frames per second.
Rate 0 captures without running the model at all, which separates capture
cost from inference cost. Measured per rate:

  * CPU (% of one core: process CPU time / wall time) and RSS;
  * model time and capture-to-result latency (mean, p95, max);
  * frames captured, processed, skipped by the cap, dropped while busy;
  * observations per second and how many were VALID;
  * UI responsiveness (lateness of a 10 ms UI-thread timer).

Blink and closure accuracy per rate come from scripts/replay_frame_rates.py,
which thins a labelled 30 fps trace offline (no second recording needed).
Saves measurements/phase31-fps-*.json. Nothing from the camera is stored.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from benchmark_perception import LagProbe, pump, pump_until, rss_mb, stats
from PySide6.QtCore import QCoreApplication
from sysmem import snapshot as memory_snapshot

from moyena.app import MoyenaApp, create_qt_app
from moyena.perception.engine import EngineConfig
from moyena.perception.events import PerceptionObservation
from moyena.perception.schema import CameraState


def main() -> int:  # noqa: PLR0915 (one linear measurement script)
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=40.0)
    ap.add_argument("--rates", default="0,5,10,15,20,30")
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    args = ap.parse_args()
    rates = [float(r) for r in args.rates.split(",")]
    cfg_dir = Path(tempfile.mkdtemp(prefix="moyena-fps-"))
    app = MoyenaApp(create_qt_app([]), cfg_dir / "config.toml", diagnostics=False)
    seen: list[PerceptionObservation] = []
    app.bus.subscribe(PerceptionObservation, seen.append)
    app.start()
    pump(2.0)

    def released() -> bool:
        p = app.perception
        return p.camera_state is CameraState.DISABLED and p.release_confirmed

    memory_at_start = memory_snapshot()
    report: dict[str, Any] = {
        "machine": platform.platform(),
        "python": platform.python_version(),
        "seconds_per_rate": args.seconds,
        "rates": {},
    }
    probe = LagProbe()
    c0, w0 = time.process_time(), time.monotonic()
    pump(10.0)
    off_cpu = (time.process_time() - c0) / (time.monotonic() - w0) * 100
    report["camera_off_cpu_pct"] = round(off_cpu, 2)

    for rate in rates:
        print(f"rate {rate:g} fps: {args.seconds:.0f} s", flush=True)
        app.perception._engine_config = EngineConfig(process_fps=rate)
        app.perception.set_enabled(True)
        if not pump_until(lambda: app.perception.camera_state is CameraState.ACTIVE, 20.0):
            report["rates"][f"{rate:g}"] = {"error": str(app.perception.camera_state)}
            app.perception.set_enabled(False)
            pump_until(released, 5.0)
            continue
        pump(3.0)  # settle: model loaded, exposure adjusted
        before = app.perception.stats()
        seen.clear()
        rss: list[float] = []
        probe.start()
        c0, w0 = time.process_time(), time.monotonic()
        next_rss = w0
        while time.monotonic() - w0 < args.seconds:
            QCoreApplication.processEvents()
            if time.monotonic() >= next_rss:
                rss.append(rss_mb())
                next_rss += 5.0
            time.sleep(0.002)
        wall = time.monotonic() - w0
        cpu = (time.process_time() - c0) / wall * 100
        lag = probe.stop()
        after = app.perception.stats()
        processed = [o for o in seen if o.inference_time is not None]
        frames = None
        if before is not None and after is not None:
            frames = {
                k: getattr(after, k) - getattr(before, k)
                for k in (
                    "frames_captured",
                    "frames_processed",
                    "frames_skipped",
                    "frames_dropped",
                    "read_failures",
                )
            }
        report["rates"][f"{rate:g}"] = {
            "cpu_pct": round(cpu, 2),
            "rss_mb_mean": round(sum(rss) / len(rss), 1) if rss else None,
            "rss_mb_max": round(max(rss), 1) if rss else None,
            "observations_per_s": round(len(seen) / wall, 2),
            "processed_per_s": round(len(processed) / wall, 2),
            "status_counts": dict(Counter(o.status.value for o in seen)),
            "inference": stats([o.inference_time for o in processed if o.inference_time]),
            "capture_to_result": stats([o.latency for o in processed if o.latency]),
            "frames": frames,
            "ui_lag": lag,
        }
        print(json.dumps(report["rates"][f"{rate:g}"]), flush=True)
        app.perception.set_enabled(False)
        pump_until(released, 5.0)
        pump(2.0)
    app.lifecycle.stop()
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"phase31-fps-{time.strftime('%Y%m%d-%H%M%S')}.json"
    report["system_memory"] = {"start": memory_at_start, "end": memory_snapshot()}
    path.write_text(json.dumps(report, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
