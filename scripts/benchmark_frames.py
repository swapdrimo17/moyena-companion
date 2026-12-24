"""How steadily the character is drawn in her real window, and what that costs.

Usage:  uv run python scripts/benchmark_frames.py [--skins fold jelly_mochi]
            [--seconds 25] [--repeats 2] [--out FILE]

The real app runs in a fresh process per skin, with the camera refused and a
throwaway config, so it can run beside an installed Moyena. On a Mac her window
is on screen meanwhile: leave the mouse away from it. Spells per run:

* ``idle``: left to herself;
* ``hushed``: as in a call;
* ``lively``: one jump after another;
* ``walking``: from one edge of the screen to the other, for one with legs.

What the Mac is really doing is kept from her, because it changes what she does:
an open microphone would hush her for the whole run. ``mic_seen`` says if one was.

Each paint is timed inside ``paintEvent``. A frame counts as late when it comes
more than half an interval after the one the timer had asked for.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from PySide6.QtGui import QPaintEvent

    from moyena.app import MoyenaApp

LIVELY = {"fold": "fold_happy_hops"}  # any other skin hops
WARM_UP_MS = 3000


def refuse_camera() -> Any:
    raise RuntimeError("benchmark_frames never uses the camera")


def memory_mb() -> float:
    out = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(os.getpid())],
        capture_output=True,
        text=True,
        check=True,
    )
    return int(out.stdout) / 1024


def summary(paints: list[tuple[float, float, float]], cpu: float, wall: float) -> dict[str, Any]:
    """``paints``: when each began, how long it took, the interval asked for."""
    begun, took, asked = (np.array(column) for column in zip(*paints, strict=True))
    gaps, wanted = np.diff(begun), asked[:-1]
    return {
        "cpu_pct": round(cpu / wall * 100, 2),
        "fps": round(len(paints) / wall, 1),
        "paint_ms_mean": round(float(took.mean()) * 1e3, 3),
        "paint_ms_p95": round(float(np.percentile(took, 95)) * 1e3, 3),
        "paint_ms_max": round(float(took.max()) * 1e3, 3),
        "gap_error_ms_p95": round(float(np.percentile(np.abs(gaps - wanted), 95)) * 1e3, 2),
        "gap_ms_max": round(float(gaps.max()) * 1e3, 1),
        "late_pct": round(float((gaps > wanted * 1.5).mean()) * 100, 2),
        "rss_mb": round(memory_mb(), 1),
    }


def time_paints(paints: list[tuple[float, float, float]]) -> None:
    """Call before the window is made: Qt looks ``paintEvent`` up only once."""
    from moyena.ui.overlay import OverlayWindow  # noqa: PLC0415
    from moyena.ui.stage import Stage  # noqa: PLC0415

    original, on_stage = OverlayWindow.paintEvent, Stage.paintEvent
    asked = [0.0]

    def timed(self: Any, event: QPaintEvent) -> None:
        start = time.perf_counter()
        original(self, event)
        asked[0] = self._frame_timer.interval() / 1000
        if not self._blank:  # else she is painted on the stage
            paints.append((start, time.perf_counter() - start, asked[0]))

    def timed_on_stage(self: Any, event: QPaintEvent) -> None:
        start = time.perf_counter()
        on_stage(self, event)
        if self.frames > 2:
            paints.append((start, time.perf_counter() - start, asked[0]))

    OverlayWindow.paintEvent = timed  # type: ignore[method-assign]
    Stage.paintEvent = timed_on_stage  # type: ignore[method-assign]


def spell(
    app: MoyenaApp,
    paints: list[tuple[float, float, float]],
    seconds: float,
    lively: str | None,
) -> dict[str, Any]:
    from PySide6.QtCore import QEventLoop, QTimer  # noqa: PLC0415

    loop, again = QEventLoop(), QTimer()

    def jump() -> None:
        if lively is not None and app.model.preview(lively):
            app.overlay.sync()

    again.timeout.connect(jump)
    if lively is not None:
        jump()
        again.start(3600)
    paints.clear()
    cpu, wall = time.process_time(), time.perf_counter()
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    loop.exec()
    result = summary(paints, time.process_time() - cpu, time.perf_counter() - wall)
    again.stop()
    return result


def pin_surroundings(app: MoyenaApp, *, mic: bool, seen: list[bool]) -> None:
    """The same surroundings from here on, whatever the sensors report."""
    from moyena.character.state import CharacterModel  # noqa: PLC0415
    from moyena.character.utility import Surroundings  # noqa: PLC0415
    from moyena.state.schema import ActivityState, ComputerState  # noqa: PLC0415

    fixed: dict[str, Any] = {
        "activity": ActivityState.UNKNOWN,
        "computer": ComputerState.AVAILABLE,
        "surroundings": Surroundings(mic_in_use=mic, hour=11),
    }

    def pinned(**reported: Any) -> bool:
        real = reported.get("surroundings")
        seen.append(real is not None and real.mic_in_use)
        return CharacterModel.set_context(app.model, **fixed)

    app.model.set_context = pinned  # type: ignore[method-assign]
    pinned()
    app.overlay.sync()


def child(skin: str, seconds: float) -> dict[str, Any]:
    from PySide6.QtCore import QEventLoop, QTimer  # noqa: PLC0415

    from moyena.app import MoyenaApp, create_qt_app  # noqa: PLC0415

    paints: list[tuple[float, float, float]] = []
    time_paints(paints)
    with tempfile.TemporaryDirectory(prefix="moyena-frames-") as tmp:
        path = Path(tmp) / "config.toml"
        path.write_text(f'[character]\nskin = "{skin}"\n')
        qt = create_qt_app([])
        app = MoyenaApp(qt, path, diagnostics=False, camera_factory=refuse_camera)
        app.start()
        loop = QEventLoop()
        QTimer.singleShot(WARM_UP_MS, loop.quit)
        loop.exec()
        seen: list[bool] = []
        result: dict[str, Any] = {
            "skin": app.renderer.skin.id,
            "platform": qt.platformName(),
            "dpr": app.overlay.devicePixelRatioF(),
        }
        for name, mic, lively in (
            ("idle", False, None),
            ("hushed", True, None),
            ("lively", False, LIVELY.get(skin, "hop")),
        ):
            pin_surroundings(app, mic=mic, seen=seen)
            result[name] = spell(app, paints, seconds, lively)
        if app.renderer.walks:
            pin_surroundings(app, mic=False, seen=seen)
            if app.overlay.take_a_walk():
                result["walking"] = spell(app, paints, seconds, None)
        result["mic_seen"] = any(seen)
        app.lifecycle.stop()
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--skins", nargs="+", default=["fold", "jelly_mochi"])
    ap.add_argument("--seconds", type=float, default=25.0)
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--child", metavar="SKIN", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.child:
        print(json.dumps(child(args.child, args.seconds)))
        return 0
    runs = []
    for _ in range(args.repeats):
        for skin in args.skins:  # in turn, so a busy minute hits both
            out = subprocess.run(
                [sys.executable, __file__, "--child", skin, "--seconds", str(args.seconds)],
                stdout=subprocess.PIPE,
                text=True,
                check=True,
                timeout=args.seconds * 4 + 60,
            )
            runs.append(json.loads(out.stdout.splitlines()[-1]))
    report = json.dumps({"machine": platform.platform(), "runs": runs}, indent=2)
    if args.out is not None:
        args.out.write_text(report)
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
