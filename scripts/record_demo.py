"""Record a short demo video of the character from a scripted scenario.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/record_demo.py OUT.mp4
            [--fps 30] [--height 300] [--size 640x480] [--list]

Renders ONLY the character overlay widget (``QWidget.grab()`` of the overlay
window, which paints the widget itself; never the screen, never the camera)
frame by frame onto a plain background with a short caption per scene, and
writes an MP4 with OpenCV. The window is never shown.

Time is virtual: the character model gets an injected clock and the overlay's
animation clock is driven by the same one, so every run of a scenario gives
the same frames. A scenario is data: a list of ``Scene(caption, seconds,
action)``. ``action`` runs once at the start of the scene. Scenes that need an
API the character does not have yet name it in ``requires`` and are skipped
(and listed) when it is missing, so a Phase 4 scene is one line, e.g.::

    optional("Stretching", 4.0, "model.preview", "stretch"),
"""

from __future__ import annotations

import argparse
import inspect
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication

import moyena.ui.overlay as overlay_module
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer

BACKGROUND = QColor(236, 239, 244)
CAPTION = QColor(46, 52, 64)


class VirtualClock:
    """Monotonic stand-in: the model and the overlay read the same time."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def monotonic(self) -> float:  # lets it stand in for the ``time`` module
        return self.now


class Demo:
    """What scene actions may touch: the model, the overlay, a quiet flag."""

    def __init__(self, clock: VirtualClock, height: int, seed: int) -> None:
        self.clock = clock
        self.bus = EventBus()
        self.model = CharacterModel(self.bus, **_supported(CharacterModel, clock=clock, seed=seed))
        self.renderer = CharacterRenderer()
        overlay_kwargs = _supported(OverlayWindow, clock=clock)
        self._real_time: Any = None
        if "clock" not in overlay_kwargs:
            # The Phase 3 overlay animates from time.monotonic(): point it at
            # the virtual clock until close().
            self._real_time = overlay_module.time  # type: ignore[attr-defined]
            overlay_module.time = clock  # type: ignore[attr-defined, assignment]
        self.overlay = OverlayWindow(
            self.model,
            self.renderer,
            height=height,
            idle_fps=24,
            active_fps=60,
            **overlay_kwargs,
        )
        self.quiet = False

    def close(self) -> None:
        self.overlay.shutdown()
        if self._real_time is not None:
            overlay_module.time = self._real_time  # type: ignore[attr-defined]


def _supported(fn: Callable[..., Any], **candidates: Any) -> dict[str, Any]:
    """The keyword arguments ``fn`` accepts (optional newer APIs)."""
    params = inspect.signature(fn).parameters
    return {k: v for k, v in candidates.items() if k in params}


def resolve(demo: Demo, path: str) -> Any:
    obj: Any = demo
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def call(path: str, *args: Any, **kwargs: Any) -> Callable[[Demo], None]:
    """Action: call ``demo.<path>(*args)`` if it exists (getattr-guarded)."""

    def action(demo: Demo) -> None:
        fn = resolve(demo, path)
        if callable(fn):
            fn(*args, **kwargs)

    return action


def steps(*actions: Callable[[Demo], None]) -> Callable[[Demo], None]:
    def action(demo: Demo) -> None:
        for a in actions:
            a(demo)

    return action


def set_quiet(on: bool) -> Callable[[Demo], None]:
    def action(demo: Demo) -> None:
        demo.quiet = on
        if on:
            demo.model.dismiss_suggestion()  # as the app does when quiet turns on
        hook = getattr(demo.model, "set_quiet", None)  # Phase 4, if the model has it
        if callable(hook):
            hook(on)

    return action


def greet_unless_quiet(demo: Demo) -> None:
    if not demo.quiet:  # the policy never asks for a greeting in quiet mode
        demo.model.greet()


@dataclass(frozen=True, slots=True)
class Scene:
    caption: str
    seconds: float
    action: Callable[[Demo], None] | None = None
    requires: str | None = None  # dotted path that must exist, e.g. "model.preview"


def optional(caption: str, seconds: float, path: str, *args: Any, **kwargs: Any) -> Scene:
    """A scene that calls ``demo.<path>(*args, **kwargs)`` and is skipped while
    that API does not exist."""
    return Scene(caption, seconds, call(path, *args, **kwargs), requires=path)


SCENARIO: list[Scene] = [
    Scene("Resting: breathing and blinking", 4.0),
    Scene("A click: a short reaction", 2.5, call("model.click")),
    Scene("Dragged: held while it moves", 2.0, call("model.begin_drag")),
    Scene("Dropped: back to rest", 1.5, call("model.end_drag")),
    Scene("Paused: asleep, animation timers stopped", 3.0, call("model.set_paused", True)),
    Scene("Resumed", 2.0, call("model.set_paused", False)),
    Scene("Greeting after a confirmed return", 3.0, call("model.greet")),
    Scene("Optional break offer", 4.0, call("model.suggest_break")),
    Scene("A click dismisses the offer", 2.0, call("model.dismiss_suggestion")),
    Scene("Quiet mode: no unsolicited greetings", 3.0, steps(set_quiet(True), greet_unless_quiet)),
    Scene("Quiet mode off", 2.0, set_quiet(False)),
    # Phase 4 scenes: skipped until the character offers the API they name.
    optional("Stretching", 4.0, "model.preview", "stretch"),
    optional("Looking around", 4.0, "model.preview", "look_around"),
    optional("Personality: curious", 6.0, "model.set_personality", curiosity=0.9),
    optional("Calm mode", 5.0, "model.set_calm", True),
]


def to_bgr(image: QImage) -> np.ndarray[Any, np.dtype[np.uint8]]:
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    buf = np.frombuffer(image.constBits(), dtype=np.uint8, count=stride * h)
    rgb = buf.reshape(h, stride)[:, : w * 3].reshape(h, w, 3)
    return np.ascontiguousarray(rgb[:, :, ::-1])


def compose(demo: Demo, size: tuple[int, int], caption: str, font: QFont) -> QImage:
    width, height = size
    canvas = QImage(width, height, QImage.Format.Format_RGB888)
    canvas.fill(BACKGROUND)
    sprite = demo.overlay.grab()  # paints the widget itself; not a screen capture
    painter = QPainter(canvas)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        band = round(height * 0.18)
        x = (width - sprite.width()) // 2
        y = (height - band - sprite.height()) // 2
        painter.drawPixmap(QPoint(x, y), sprite)
        painter.setPen(CAPTION)
        painter.setFont(font)
        painter.drawText(
            QRect(0, height - band, width, band),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            caption,
        )
    finally:
        painter.end()
    return canvas


def record(
    out: Path,
    scenario: list[Scene],
    *,
    fps: int = 30,
    height: int = 300,
    size: tuple[int, int] = (640, 480),
    seed: int = 7,
) -> dict[str, Any]:
    QApplication.instance() or QApplication(sys.argv[:1])
    clock = VirtualClock()
    demo = Demo(clock, height, seed)
    font = QFont()
    font.setPixelSize(max(12, size[1] // 20))
    out.parent.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter.fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out), fourcc, float(fps), size)
    if not writer.isOpened():
        raise RuntimeError(f"OpenCV cannot write {out}")
    frames, played, skipped = 0, [], []
    try:
        for scene in scenario:
            if scene.requires is not None and resolve(demo, scene.requires) is None:
                skipped.append(scene.caption)
                continue
            if scene.action is not None:
                scene.action(demo)
            played.append(scene.caption)
            for _ in range(round(scene.seconds * fps)):
                demo.model.update()  # apply deadlines at virtual time
                writer.write(to_bgr(compose(demo, size, scene.caption, font)))
                frames += 1
                clock.now += 1.0 / fps
    finally:
        writer.release()
        demo.close()
    return {
        "path": str(out),
        "frames": frames,
        "fps": fps,
        "seconds": round(frames / fps, 2),
        "bytes": out.stat().st_size if out.exists() else 0,
        "scenes": played,
        "skipped": skipped,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path, nargs="?", help="output .mp4 path")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--height", type=int, default=300, help="character window height (px)")
    ap.add_argument("--size", default="640x480", help="video size WIDTHxHEIGHT")
    ap.add_argument("--seed", type=int, default=7, help="passed to the model if it takes one")
    ap.add_argument("--list", action="store_true", help="list the scenario and exit")
    args = ap.parse_args()
    if args.list or args.out is None:
        for s in SCENARIO:
            extra = f"  (needs {s.requires})" if s.requires else ""
            print(f"{s.seconds:4.1f} s  {s.caption}{extra}")
        return 0 if args.list else 2
    w, h = (int(v) for v in args.size.lower().split("x"))
    result = record(
        args.out, SCENARIO, fps=args.fps, height=args.height, size=(w, h), seed=args.seed
    )
    print(
        f"wrote {result['path']}: {result['frames']} frames, {result['seconds']} s at "
        f"{result['fps']} fps, {result['bytes']} bytes"
    )
    print("scenes:", "; ".join(result["scenes"]))
    if result["skipped"]:
        print("skipped (API not available yet):", "; ".join(result["skipped"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
