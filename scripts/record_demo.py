"""Record a demo video of the character from a scripted scenario.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/record_demo.py OUT.mp4
            [--fps 30] [--height 340] [--size 960x540] [--stills DIR] [--h264] [--list]
            [--skin ID]

Renders ONLY the character overlay widgets (``QWidget.grab()``, which paints
the widget itself; never the screen, never the camera) frame by frame onto a
plain background with a caption per scene, and writes an MP4 with OpenCV
(``--h264`` re-encodes it with ffmpeg, if installed, for browsers). The
windows are never shown. ``--stills DIR`` also saves a PNG of chosen frames.

Time is virtual: each character model gets an injected clock and the
overlay's animation clock is driven by the same one, so every run gives the
same frames. Between scenes the clock may run on without recording
(``Scene.preroll``), e.g. to start the natural-idle scene a few seconds before
the next flourish is due; what is shown is still the character's own timing.

A scenario is data: ``Scene(caption, seconds, action, events=((offset,
action), ...))``. Scenes that need an API the character does not have name it
in ``requires`` and are skipped (and listed) when it is missing.

Developer preview (``CharacterModel.preview``) plays one ambient behaviour on
request; the captions say so where it is used.
"""

from __future__ import annotations

import argparse
import math
import shutil
import subprocess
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
from moyena.appearance.skins import skin_named
from moyena.character.personality import Personality
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer

BACKGROUND = QColor(236, 239, 244)
CAPTION = QColor(46, 52, 64)
LABEL = QColor(94, 104, 122)
EXTRA_SEED = 7  # the second character's seed is --seed + this
ENERGETIC = Personality(energy=0.9, curiosity=0.9, sleepiness=0.0, restraint=0.1)

Action = Callable[["Demo"], None]


class VirtualClock:
    """Monotonic stand-in: the models and the overlays read the same time."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def monotonic(self) -> float:  # lets it stand in for the ``time`` module
        return self.now


SKIN_ID: str | None = None  # set by --skin


@dataclass
class Character:
    model: CharacterModel
    overlay: OverlayWindow
    label: str = ""


class Demo:
    """What scene actions may touch: the main character (``model``), and any
    extra characters shown beside it (``extra``)."""

    def __init__(self, clock: VirtualClock, height: int, seed: int) -> None:
        self.clock = clock
        self.height = height
        self.seed = seed
        self.bus = EventBus()
        # The overlay animates from time.monotonic(): point it at the virtual
        # clock until close().
        self._real_time: Any = overlay_module.time  # type: ignore[attr-defined]
        overlay_module.time = clock  # type: ignore[attr-defined, assignment]
        self.main = self.character(None, seed)
        self.extra: list[Character] = []
        self.offset = (0, 0)  # where the main character is drawn (drag scenes)

    @property
    def model(self) -> CharacterModel:
        return self.main.model

    @property
    def characters(self) -> list[Character]:
        return [self.main, *self.extra]

    def character(self, personality: Personality | None, seed: int, label: str = "") -> Character:
        model = CharacterModel(
            self.bus, clock=self.clock, ambient=True, personality=personality, seed=seed
        )
        renderer = CharacterRenderer()
        if SKIN_ID is not None:
            renderer.set_skin(skin_named(SKIN_ID))
        overlay = OverlayWindow(model, renderer, height=self.height, idle_fps=24, active_fps=60)
        return Character(model, overlay, label)

    def update(self) -> None:
        for c in self.characters:
            c.model.update()  # apply deadlines at virtual time

    def close(self) -> None:
        for c in self.characters:
            c.overlay.shutdown()
        overlay_module.time = self._real_time  # type: ignore[attr-defined]


def resolve(demo: Demo, path: str) -> Any:
    obj: Any = demo
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def call(path: str, *args: Any, **kwargs: Any) -> Action:
    """Action: call ``demo.<path>(*args)`` if it exists (getattr-guarded)."""

    def action(demo: Demo) -> None:
        fn = resolve(demo, path)
        if callable(fn):
            fn(*args, **kwargs)

    return action


def steps(*actions: Action) -> Action:
    def action(demo: Demo) -> None:
        for a in actions:
            a(demo)

    return action


def context(*, quiet: bool | None = None, calm: bool | None = None) -> Action:
    """Quiet or calm mode, as the app's menu sets them."""

    def action(demo: Demo) -> None:
        if quiet:
            demo.model.withdraw_suggestion()  # as MoyenaApp.toggle_quiet does
        demo.model.set_context(quiet=quiet, calm=calm)

    return action


def show_personalities(demo: Demo) -> None:
    demo.main.label = "restrained (default)"
    demo.extra = [demo.character(ENERGETIC, demo.seed + EXTRA_SEED, "energetic and curious")]


def hide_personalities(demo: Demo) -> None:
    for c in demo.extra:
        c.overlay.shutdown()
    demo.extra = []
    demo.main.label = ""


def until_flourish(
    *, lead: float = 2.5, settled: float = 60.0, which: int = 0, others_after: float = 0.0
) -> PreRoll:
    """Pre-roll until character ``which`` is settled and its next flourish is
    at most ``lead`` seconds away, and every other character's next flourish
    at least ``others_after`` seconds away (capped at 5 min of virtual time).
    It picks the moment to start filming; the behaviour itself is untouched."""

    def next_in(c: Character) -> float | None:
        snap = c.model.snapshot().ambient
        return None if snap is None else snap.next_flourish_in

    def ready(demo: Demo) -> bool:
        chars = demo.characters
        chosen = chars[min(which, len(chars) - 1)]
        snap = chosen.model.snapshot().ambient
        if snap is None or snap.next_flourish_in is None:
            return True
        if snap.settled_for < settled or not 0.0 < snap.next_flourish_in <= lead:
            return False
        rest = [next_in(c) for c in chars if c is not chosen]
        return all(n is None or n >= others_after for n in rest)

    return PreRoll(ready, limit=300.0)


@dataclass(frozen=True, slots=True)
class PreRoll:
    ready: Callable[[Demo], bool]
    limit: float


def drag_path(progress: float) -> tuple[int, int]:
    """Picked up, carried to the right and back, put down where it was (the
    drop comes at 2.6 of 3 s)."""
    s = math.sin(math.pi * min(progress / 0.85, 1.0))
    return round(150 * s), round(-30 * s)


@dataclass(frozen=True, slots=True)
class Scene:
    caption: str
    seconds: float
    action: Action | None = None
    events: tuple[tuple[float, Action], ...] = ()  # (seconds into the scene, action)
    requires: str | None = None  # dotted path that must exist, e.g. "model.preview"
    preroll: PreRoll | None = None
    motion: Callable[[float], tuple[int, int]] | None = None  # main sprite offset
    stills: tuple[tuple[float, str], ...] = ()  # (seconds into the scene, file stem)
    after: Action | None = None  # runs when the scene ends


def preview(behaviour: str) -> Action:
    return call("model.preview", behaviour)


SCENARIO: list[Scene] = [
    Scene(
        "Natural idle: breathing, blinking, now and then a small flourish",
        13.0,
        preroll=until_flourish(lead=3.0),
        stills=((4.0, "01-natural-idle"),),
    ),
    Scene(
        "Blinking, then looking around (developer preview)",
        6.0,
        preview("blink"),
        events=((1.2, preview("look_around")),),
        requires="model.preview",
        stills=((3.0, "02-looking-around"),),
    ),
    Scene(
        "Stretching (developer preview)",
        4.5,
        preview("stretch"),
        requires="model.preview",
        stills=((1.3, "03-stretching"),),
    ),
    Scene(
        "Excited little hops, in place (developer preview)",
        3.0,
        preview("hop"),
        requires="model.preview",
        stills=((0.4, "03b-hopping"),),
    ),
    Scene(
        "Switching app or desktop (macOS): one jump at once",
        2.5,
        call("model.arrive"),
        requires="model.arrive",
        stills=((0.25, "03c-arrival"),),
    ),
    Scene("A click: a short reaction", 2.5, call("model.click"), stills=((0.35, "04-click"),)),
    Scene(
        "Dragged: held while it moves, then put down",
        3.0,
        call("model.begin_drag"),
        events=((2.6, call("model.end_drag")),),
        motion=drag_path,
    ),
    Scene(
        "Smooth transitions: a click interrupts a stretch",
        4.5,
        preview("stretch"),
        events=((1.4, call("model.click")),),
        requires="model.preview",
    ),
    Scene(
        "Personality: two temperaments side by side, same moment",
        22.0,
        show_personalities,
        preroll=until_flourish(lead=1.5, which=1, others_after=12.0),
        stills=((15.4, "05-personalities"),),
        after=hide_personalities,
    ),
    Scene("An optional break offer", 3.0, call("model.suggest_break")),
    Scene(
        "Quiet mode: the offer is withdrawn; no unsolicited greetings",
        4.0,
        context(quiet=True),
        requires="model.withdraw_suggestion",
    ),
    Scene(
        "Calm mode: breathing and blinking only",
        6.0,
        steps(context(quiet=False), context(calm=True)),
        after=context(calm=False),
    ),
    Scene(
        "Camera off (the default): no badge; a greeting after the screen unlocks",
        4.5,
        call("model.greet"),
        stills=((0.5, "06-camera-off-greeting"),),
    ),
    Scene("Paused: asleep, animation timers stopped", 3.0, call("model.set_paused", True)),
    Scene("Resumed", 2.0, call("model.set_paused", False)),
]


def to_bgr(image: QImage) -> np.ndarray[Any, np.dtype[np.uint8]]:
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    w, h, stride = image.width(), image.height(), image.bytesPerLine()
    buf = np.frombuffer(image.constBits(), dtype=np.uint8, count=stride * h)
    rgb = buf.reshape(h, stride)[:, : w * 3].reshape(h, w, 3)
    return np.ascontiguousarray(rgb[:, :, ::-1])


def compose(demo: Demo, size: tuple[int, int], caption: str, fonts: tuple[QFont, QFont]) -> QImage:
    width, height = size
    canvas = QImage(width, height, QImage.Format.Format_RGB888)
    canvas.fill(BACKGROUND)
    chars = demo.characters
    sprites = [c.overlay.grab() for c in chars]  # paints the widget; not a screen capture
    painter = QPainter(canvas)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        band = round(height * 0.16)
        slot = width // len(sprites)
        for i, (c, sprite) in enumerate(zip(chars, sprites, strict=True)):
            dx, dy = demo.offset if i == 0 else (0, 0)
            x = slot * i + (slot - sprite.width()) // 2 + dx
            y = (height - band - sprite.height()) // 2 + dy
            painter.drawPixmap(QPoint(x, y), sprite)
            if c.label:
                painter.setPen(LABEL)
                painter.setFont(fonts[1])
                painter.drawText(
                    QRect(slot * i, y + sprite.height(), slot, round(band * 0.5)),
                    int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                    c.label,
                )
        painter.setPen(CAPTION)
        painter.setFont(fonts[0])
        painter.drawText(
            QRect(0, height - band, width, band),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
            caption,
        )
    finally:
        painter.end()
    return canvas


def run_preroll(demo: Demo, pre: PreRoll, fps: int) -> float:
    """Advance virtual time without recording until ``pre.ready``. The last
    few frames are painted (and dropped) so pose blending is current."""
    dt, elapsed = 1.0 / fps, 0.0
    while elapsed < pre.limit and not pre.ready(demo):
        demo.clock.now += dt
        elapsed += dt
        demo.update()
    for _ in range(round(0.3 * fps)):
        for c in demo.characters:
            c.overlay.grab()
        demo.clock.now += dt
        elapsed += dt
        demo.update()
    return elapsed


def record(
    out: Path,
    scenario: list[Scene],
    *,
    fps: int = 30,
    height: int = 340,
    size: tuple[int, int] = (960, 540),
    seed: int = 7,
    stills: Path | None = None,
) -> dict[str, Any]:
    QApplication.instance() or QApplication(sys.argv[:1])
    clock = VirtualClock()
    demo = Demo(clock, height, seed)
    font, small = QFont(), QFont()
    font.setPixelSize(max(12, size[1] // 22))
    small.setPixelSize(max(10, size[1] // 30))
    out.parent.mkdir(parents=True, exist_ok=True)
    if stills is not None:
        stills.mkdir(parents=True, exist_ok=True)
    fourcc = cv2.VideoWriter.fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(out), fourcc, float(fps), size)
    if not writer.isOpened():
        raise RuntimeError(f"OpenCV cannot write {out}")
    frames, played, skipped, saved = 0, [], [], []
    prerolled = 0.0
    try:
        for scene in scenario:
            if scene.requires is not None and resolve(demo, scene.requires) is None:
                skipped.append(scene.caption)
                continue
            if scene.action is not None:
                scene.action(demo)
            if scene.preroll is not None:
                prerolled += run_preroll(demo, scene.preroll, fps)
            played.append(scene.caption)
            events = sorted(scene.events, key=lambda e: e[0])
            shots = {round(at * fps): stem for at, stem in scene.stills}
            n = round(scene.seconds * fps)
            for i in range(n):
                while events and events[0][0] * fps <= i:
                    events.pop(0)[1](demo)
                demo.offset = scene.motion(i / max(n - 1, 1)) if scene.motion else (0, 0)
                demo.update()
                image = compose(demo, size, scene.caption, (font, small))
                writer.write(to_bgr(image))
                if stills is not None and i in shots:
                    path = stills / f"{shots[i]}.png"
                    image.save(str(path))
                    saved.append(str(path))
                frames += 1
                clock.now += 1.0 / fps
            if scene.after is not None:
                scene.after(demo)
    finally:
        writer.release()
        demo.close()
    return {
        "path": str(out),
        "frames": frames,
        "fps": fps,
        "seconds": round(frames / fps, 2),
        "prerolled_seconds": round(prerolled, 1),
        "bytes": out.stat().st_size if out.exists() else 0,
        "scenes": played,
        "skipped": skipped,
        "stills": saved,
    }


def to_h264(path: Path) -> bool:
    """Re-encode with ffmpeg (H.264, yuv420p) so browsers can play it."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return False
    tmp = path.with_suffix(".h264.mp4")
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(path), "-c:v", "libx264"]
    cmd += ["-pix_fmt", "yuv420p", "-crf", "20", "-movflags", "+faststart", str(tmp)]
    if subprocess.run(cmd, check=False).returncode != 0:
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(path)
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path, nargs="?", help="output .mp4 path")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--height", type=int, default=340, help="character window height (px)")
    ap.add_argument("--size", default="960x540", help="video size WIDTHxHEIGHT")
    ap.add_argument("--seed", type=int, default=7, help="ambient behaviour seed")
    ap.add_argument("--stills", type=Path, help="also save PNG stills here")
    ap.add_argument("--h264", action="store_true", help="re-encode with ffmpeg (H.264)")
    ap.add_argument("--list", action="store_true", help="list the scenario and exit")
    ap.add_argument("--skin", help="skin id (default: the renderer's default, classic)")
    args = ap.parse_args()
    global SKIN_ID  # noqa: PLW0603 - a script-level option read by Demo.character
    SKIN_ID = args.skin
    if args.list or args.out is None:
        for s in SCENARIO:
            extra = f"  (needs {s.requires})" if s.requires else ""
            print(f"{s.seconds:4.1f} s  {s.caption}{extra}")
        return 0 if args.list else 2
    w, h = (int(v) for v in args.size.lower().split("x"))
    result = record(
        args.out,
        SCENARIO,
        fps=args.fps,
        height=args.height,
        size=(w, h),
        seed=args.seed,
        stills=args.stills,
    )
    if args.h264 and to_h264(args.out):
        result["bytes"] = args.out.stat().st_size
        result["codec"] = "h264"
    print(
        f"wrote {result['path']}: {result['frames']} frames, {result['seconds']} s at "
        f"{result['fps']} fps, {result['bytes']} bytes "
        f"({result['prerolled_seconds']} s of virtual time not recorded)"
    )
    print("scenes:", "; ".join(result["scenes"]))
    if result["skipped"]:
        print("skipped (API not available):", "; ".join(result["skipped"]))
    for path in result["stills"]:
        print("still:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
