"""Phase 5A: what the appearance engine costs, per skin, against a baseline.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/benchmark_appearance.py
            [--frames 3000] [--idle-seconds 30] [--repeats 2] [--out measurements]

Two measurements, each with the camera OFF (a camera factory that refuses to
open is installed) and a throwaway config:

1. Paint cost: ``CharacterRenderer.paint`` into an offscreen 102 x 120 image
   (device pixel ratio 1 and 2), ``--frames`` frames per case, timed with
   ``perf_counter``. Cases use only the paint() API that existed before
   Phase 5A, so the same code measures the old renderer: idle (breathing,
   t advancing at 60 fps), a click reaction, a greeting, a break offer and a
   drag. With the appearance engine present, a "roll" case also turns the
   body by Pose.roll through the renderer's draw().
2. Idle CPU and memory: the real app in a fresh child process per skin, shown
   and resting for ``--idle-seconds`` (process CPU time / wall time, percent
   of one core; RSS at the end and the peak).

Run it once in this tree and once with PYTHONPATH pointing at an older
``src`` (e.g. an export of 7fe965e) to get the baseline; the skin setting is
then ignored, because the old config loader ignores unknown keys.
Saves measurements/appearance-benchmark-*.json. Nothing about the user is
recorded.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

HAVE_SKINS = True
try:
    from moyena.appearance.skins import SKINS
except ImportError:  # the baseline tree has no appearance package
    HAVE_SKINS = False
    SKINS = {}


def refuse_camera() -> Any:
    raise RuntimeError("benchmark_appearance never uses the camera")


def rss_mb() -> float:
    try:
        with open("/proc/self/statm") as fh:
            pages = int(fh.read().split()[1])
        return pages * resource.getpagesize() / 1e6
    except OSError:  # macOS: no /proc; ru_maxrss is in bytes there
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6


def peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 1e6 if sys.platform == "darwin" else peak / 1e3


def us_stats(seconds: list[float]) -> dict[str, float]:
    arr = np.array(seconds) * 1e6
    return {
        "mean_us": round(float(arr.mean()), 1),
        "p50_us": round(float(np.percentile(arr, 50)), 1),
        "p95_us": round(float(np.percentile(arr, 95)), 1),
        "max_us": round(float(arr.max()), 1),
    }


def paint_cost(skin: str | None, frames: int, dpr: int) -> dict[str, Any]:
    from PySide6.QtGui import QImage, QPainter  # noqa: PLC0415

    from moyena.character.ambient import AmbientView  # noqa: PLC0415
    from moyena.core.events import CharacterState as S  # noqa: PLC0415
    from moyena.ui.renderer import CharacterRenderer  # noqa: PLC0415

    def renderer() -> Any:
        if skin is None:
            return CharacterRenderer()
        return CharacterRenderer(SKINS[skin], seed=1)

    # The window each skin has at the default height of 120.
    height = round(120 * (1.0 if skin is None else SKINS[skin].window_scale))
    width = round(height * (0.85 if skin is None else SKINS[skin].window_ratio))
    image = QImage(width * dpr, height * dpr, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    cases: dict[str, Any] = {
        "idle": (S.IDLE, lambda i: {"ambient": AmbientView("breathe", (i % 200) / 200, False)}),
        "click": (S.REACTING, lambda i: {"reaction_progress": (i % 72) / 72}),
        "greeting": (S.GREETING, lambda i: {"reaction_progress": (i % 96) / 96}),
        "break_offer": (S.SUGGESTING_BREAK, lambda i: {}),
        "drag": (S.DRAGGING, lambda i: {}),
    }
    out: dict[str, Any] = {}
    for name, (state, extra) in cases.items():
        r = renderer()
        times = []
        painter = QPainter(image)
        try:
            for i in range(frames + 50):
                image.fill(0)
                t0 = time.perf_counter()
                r.paint(painter, width, height, state, t=10.0 + i / 60, key=1, **extra(i))
                if i >= 50:  # warm-up frames build caches
                    times.append(time.perf_counter() - t0)
        finally:
            painter.end()
        out[name] = us_stats(times)
    if skin is not None and SKINS[skin].rig == "blob":
        from moyena.appearance.expressions import FACES  # noqa: PLC0415
        from moyena.character.pose import Pose  # noqa: PLC0415

        r = renderer()
        faces = list(FACES.values())
        times = []
        painter = QPainter(image)
        try:
            for i in range(frames + 50):
                image.fill(0)
                pose = Pose(0.0, 1.0, "open", look=0.5, roll=i * 0.08 % (2 * math.pi))
                t0 = time.perf_counter()
                r.draw(painter, width, height, pose, faces[i % len(faces)])
                if i >= 50:
                    times.append(time.perf_counter() - t0)
        finally:
            painter.end()
        out["roll_all_expressions"] = us_stats(times)
    return out


def idle_child(skin: str, seconds: float) -> dict[str, Any]:
    """Run the real app idle (camera off) and report CPU and memory."""
    from PySide6.QtCore import QEventLoop, QTimer  # noqa: PLC0415

    from moyena import config as cfg  # noqa: PLC0415
    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415

    with tempfile.TemporaryDirectory(prefix="moyena-appbench-") as tmp:
        path = Path(tmp) / "config.toml"
        path.write_text(f'[character]\nskin = "{skin}"\n')
        qt = create_qt_app([])
        app = MoyenaApp(qt, path, diagnostics=False, camera_factory=refuse_camera)
        app.start()
        loop = QEventLoop()
        QTimer.singleShot(3000, loop.quit)  # warm-up
        loop.exec()
        rss_start = rss_mb()
        c0, w0 = time.process_time(), time.monotonic()
        QTimer.singleShot(round(seconds * 1000), loop.quit)
        loop.exec()
        cpu = (time.process_time() - c0) / (time.monotonic() - w0) * 100.0
        result = {
            "skin_in_use": getattr(getattr(app.renderer, "skin", None), "id", "baseline"),
            "camera_enabled": app.perception.enabled,
            "cpu_pct": round(cpu, 2),
            "rss_mb_start": round(rss_start, 1),
            "rss_mb_end": round(rss_mb(), 1),
            "peak_rss_mb": round(peak_rss_mb(), 1),
            "frames": app.overlay.frame_ticks,
            "config_skin": getattr(cfg.load(path).character, "skin", None),
        }
        app.lifecycle.stop()
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=3000)
    ap.add_argument("--idle-seconds", type=float, default=30.0)
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--out", type=Path, default=Path("measurements"))
    ap.add_argument("--label", default="")
    ap.add_argument("--idle-child", metavar="SKIN", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.idle_child:
        print(json.dumps(idle_child(args.idle_child, args.idle_seconds)))
        return 0

    from moyena.app import create_qt_app  # noqa: PLC0415

    create_qt_app([])
    skins: list[str | None] = list(SKINS) if HAVE_SKINS else [None]
    label = args.label or ("phase5a" if HAVE_SKINS else "baseline")
    report: dict[str, Any] = {
        "label": label,
        "machine": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
        },
        "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "frames_per_case": args.frames,
        "paint": {},
        "idle": {},
    }
    for skin in skins:
        name = skin or "baseline"
        for dpr in (1, 2):
            print(f"paint: {name} at {dpr}x", flush=True)
            report["paint"][f"{name}@{dpr}x"] = paint_cost(skin, args.frames, dpr)
    for rep in range(args.repeats):
        for skin in skins:
            name = skin or "baseline"
            print(f"idle: {name} (run {rep + 1})", flush=True)
            out = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    "--idle-child",
                    skin or "classic",
                    "--idle-seconds",
                    str(args.idle_seconds),
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=args.idle_seconds + 120,
            )
            report["idle"].setdefault(name, []).append(json.loads(out.stdout.splitlines()[-1]))
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"appearance-benchmark-{label}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"saved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
