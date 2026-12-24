"""What FOLD's activities cost on this machine: CPU and paint time, one by one.

Usage:  uv run python scripts/benchmark_fold_scenes.py [--seconds 25]
            [--only fold_typing_away,...] [--out scenes.json]

Runs the real app with the camera refused and a throwaway config in a temporary
directory, starts one activity after another and measures the process while each
plays ("rest" is her standing by herself). An activity shorter than ``--seconds``
is started again. Nothing about the user is read or kept.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path
from typing import Any

from benchmark_character import Instruments, ms_stats, refuse_camera
from benchmark_perception import pump, rss_mb

from moyena.app import MoyenaApp, create_qt_app
from moyena.character.fold.activities import implemented


def measure(app: MoyenaApp, inst: Instruments, scene: str | None, seconds: float) -> dict[str, Any]:
    paints = len(inst.paint_seconds)
    wall, cpu = time.perf_counter(), time.process_time()
    end = wall + seconds
    while (left := end - time.perf_counter()) > 0.0:
        ambient = app.model.ambient
        if scene is None:
            app.model.preview("breathe")
        elif ambient is None or ambient.id != scene:
            app.model.preview(scene)
        app.overlay.sync()
        pump(min(left, 0.25))
    wall, cpu = time.perf_counter() - wall, time.process_time() - cpu
    painted = inst.paint_seconds[paints:]
    return {
        "cpu_percent": round(100.0 * cpu / wall, 2),
        "frames_per_second": round(len(painted) / wall, 1),
        "paint": ms_stats(painted),
        "rss_mb": round(rss_mb(), 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--seconds", type=float, default=25.0)
    ap.add_argument("--only", default="")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    scenes = [s for s in args.only.split(",") if s] or [a.id for a in implemented()]
    report: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="moyena-scenes-") as folder:
        qt = create_qt_app([])
        app = MoyenaApp(
            qt, Path(folder) / "config.toml", diagnostics=False, camera_factory=refuse_camera
        )
        inst = Instruments(app)
        app.start()
        pump(4.0)
        for name, scene in [("rest", None), *((s, s) for s in scenes), ("rest again", None)]:
            report[name] = found = measure(app, inst, scene, args.seconds)
            print(
                f"{name:24} {found['cpu_percent']:6.2f} % CPU  "
                f"{found['frames_per_second']:5.1f} fps  "
                f"paint {found['paint'].get('mean_ms', 0.0):5.2f} ms  "
                f"{found['rss_mb']:6.1f} MB",
                flush=True,
            )

    if args.out is not None:
        args.out.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
