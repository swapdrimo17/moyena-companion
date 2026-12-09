"""Record a short demo of autonomous movement (Phase 5B) on a mock screen.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/record_movement_demo.py OUT.mp4
            [--fps 30] [--seed 0] [--stills DIR] [--h264]

Renders ONLY the character's own overlay window (``QWidget.grab()``, which
paints the widget; never the screen) onto a drawn mock desktop: a menu bar,
a Dock, and the available area between them, which is what the overlay is
told the screen is. Time is virtual (one clock for the model and the
overlay), the overlay's frame callback is called once per video frame, and
the ambient selector and the trip planner are seeded, so every run gives
the same frames.

Scenes: stay put (the default); explore a little (roll, stop and look, a
short hop, turn, roll back); a press stops a roll at once; return to the
resting place; a pause lets a roll coast to a stop.

The renderer does not draw ``Pose.roll`` yet (the body's look is Phase 5A).
So that the rolling can be seen, the demo draws small "seam" ticks round the
body, turned by the roll angle the movement controller sets. Those ticks are
drawn by this script only and say so on screen.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QApplication
from record_demo import VirtualClock, to_bgr, to_h264

import moyena.ui.overlay as overlay_module
from moyena.character.behaviours import EXPLORE
from moyena.character.locomotion import Locomotion, Trip
from moyena.character.movement import Point, Rect
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer

SIZE = (960, 540)
MENU_BAR = 24
DOCK = 62
# What the overlay is told is the screen's available area: below the menu
# bar, above the Dock.
AREA = Rect(0, MENU_BAR, SIZE[0], SIZE[1] - MENU_BAR - DOCK)
HEIGHT = 120  # the default character window height
HOME = Point(620, AREA.bottom - HEIGHT - 8)
RANGE = 0.3  # of the screen width

DESKTOP = QColor(214, 222, 232)
BAR = QColor(244, 245, 247)
DOCK_FILL = QColor(250, 250, 252, 200)
CAPTION = QColor(46, 52, 64)
NOTE = QColor(110, 118, 132)
HOME_MARK = QColor(120, 160, 150)
TICK = QColor(40, 70, 66, 170)


@dataclass
class Rig:
    clock: VirtualClock
    model: CharacterModel
    overlay: OverlayWindow
    renderer: CharacterRenderer

    @property
    def loco(self) -> Locomotion:
        return self.overlay.locomotion

    def step(self, dt: float) -> None:
        """One video frame: time passes; the deadline and frame timers do
        what they would have done in the event loop."""
        self.clock.now += dt
        self.overlay.sync()  # what the deadline timer does when a clip ends
        if self.overlay.frame_timer_active:
            self.overlay._on_frame()


Action = Callable[[Rig], None]


@dataclass(frozen=True, slots=True)
class Scene:
    caption: str
    seconds: float
    action: Action | None = None
    events: tuple[tuple[float, Action], ...] = ()
    stills: tuple[tuple[float, str], ...] = ()


def explore(rig: Rig) -> None:
    """Start an explore clip now (developer preview), as the selector would."""
    rig.model.preview(EXPLORE)
    rig.overlay.sync()


def press(rig: Rig) -> None:
    _mouse(rig.overlay, QMouseEvent.Type.MouseButtonPress)


def release(rig: Rig) -> None:
    _mouse(rig.overlay, QMouseEvent.Type.MouseButtonRelease)


def _mouse(overlay: OverlayWindow, kind: QMouseEvent.Type) -> None:
    local = QPoint(overlay.width() // 2, int(overlay.height() * 0.6))
    held = Qt.MouseButton.LeftButton
    buttons = Qt.MouseButton.NoButton if kind is QMouseEvent.Type.MouseButtonRelease else held
    event = QMouseEvent(
        kind,
        QPointF(local),
        QPointF(overlay.mapToGlobal(local)),
        held,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(overlay, event)


def set_movement(on: bool) -> Action:
    def action(rig: Rig) -> None:
        rig.model.set_movement("normal" if on else None)
        rig.overlay.set_movement(on, RANGE)

    return action


def pause(paused: bool) -> Action:
    def action(rig: Rig) -> None:
        rig.model.set_paused(paused)
        rig.overlay.set_animating(not paused)

    return action


def go_home(rig: Rig) -> None:
    rig.overlay.return_home()


def steps(*actions: Action) -> Action:
    def action(rig: Rig) -> None:
        for a in actions:
            a(rig)

    return action


SCENARIO: list[Scene] = [
    Scene(
        "Stay Put (the default): it stays where you put it",
        2.5,
        steps(set_movement(False), explore),
        stills=((1.0, "m1-stay-put"),),
    ),
    Scene(
        "Explore a Little: roll, stop and look, a short hop, turn, roll back",
        7.0,
        steps(set_movement(True), explore),
        stills=(
            (0.3, "m2-ready"),
            (1.2, "m3-rolling"),
            (2.6, "m4-look"),
            (3.5, "m5-hop"),
            (4.1, "m6-turn"),
            (5.0, "m7-rolling-back"),
        ),
    ),
    Scene(
        "A press stops it at once (here a click: a short reaction)",
        3.0,
        explore,
        events=((1.3, press), (1.45, release)),
        stills=((1.35, "m8-pressed"),),
    ),
    Scene(
        "Return to Resting Place (from the menu)",
        5.5,
        explore,
        events=((2.6, go_home),),
        stills=((3.6, "m9-return"),),
    ),
    Scene(
        "Paused mid-roll: it coasts to a stop, then sleeps",
        3.0,
        explore,
        events=((1.2, pause(True)),),
        stills=((2.5, "m10-paused"),),
    ),
]


def find_seed(clock: VirtualClock, wanted: frozenset[str], limit: int = 400) -> int:
    """The first model seed whose first exploration (as the overlay would plan
    it) includes every segment kind in ``wanted``. A dry run; nothing drawn."""
    for seed in range(limit):
        rig = make_rig(clock, seed)
        try:
            set_movement(True)(rig)
            explore(rig)
            trip: Trip | None = rig.loco.trip
            if trip is not None and wanted <= {s.kind for s in trip.segments}:
                return seed
        finally:
            rig.overlay.shutdown()
    raise RuntimeError(f"no seed below {limit} plans {sorted(wanted)}")


def make_rig(clock: VirtualClock, seed: int) -> Rig:
    model = CharacterModel(EventBus(), clock=clock, ambient=True, seed=seed)
    renderer = CharacterRenderer()
    overlay = OverlayWindow(model, renderer, height=HEIGHT, idle_fps=24, active_fps=60)
    overlay.place(HOME)
    overlay.show()  # offscreen platform: nothing appears on any real screen
    overlay.set_animating(True)
    for _ in range(3):
        QApplication.processEvents()
    return Rig(clock, model, overlay, renderer)


def draw_roll_ticks(p: QPainter, rig: Rig, origin: QPoint) -> None:
    """Seam ticks round the body, turned by the controller's roll angle.
    Drawn by the demo only; the renderer does not draw roll yet (Phase 5A)."""
    motion = rig.loco.pose_motion(rig.clock.now)
    roll = 0.0 if motion is None else motion.roll
    lift = 0.0 if motion is None else motion.lift
    w, h = rig.overlay.width(), rig.overlay.height()
    body = rig.renderer.body_rect(w, h)
    cx = origin.x() + body.center().x()
    cy = origin.y() + body.center().y() - lift * h
    rx, ry = body.width() / 2.0, body.height() / 2.0
    p.setPen(QPen(TICK, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for i in range(8):
        a = roll + i * math.pi / 4.0
        c, s = math.cos(a), math.sin(a)
        p.drawLine(
            QPointF(cx + c * rx * 0.80, cy + s * ry * 0.80),
            QPointF(cx + c * rx * 0.93, cy + s * ry * 0.93),
        )


def compose(rig: Rig, caption: str, fonts: tuple[QFont, QFont]) -> QImage:
    w, h = SIZE
    canvas = QImage(w, h, QImage.Format.Format_RGB888)
    canvas.fill(DESKTOP)
    sprite = rig.overlay.grab()  # paints the widget itself; not a screen capture
    p = QPainter(canvas)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(QRect(0, 0, w, MENU_BAR), BAR)
        dock = QRectF(w * 0.2, h - DOCK + 8, w * 0.6, DOCK - 14)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(DOCK_FILL)
        p.drawRoundedRect(dock, 14, 14)
        # The resting place: a faint mark under where the user put it.
        home = rig.loco.home
        if home is not None:
            p.setPen(QPen(HOME_MARK, 2, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            mark = QRectF(home.x + 12, home.y + rig.overlay.height() - 6, 78, 6)
            p.drawRoundedRect(mark, 3, 3)
        origin = QPoint(rig.overlay.x(), rig.overlay.y())
        p.drawPixmap(origin, sprite)
        draw_roll_ticks(p, rig, origin)
        p.setPen(CAPTION)
        p.setFont(fonts[0])
        p.drawText(QRect(0, MENU_BAR + 18, w, 34), int(Qt.AlignmentFlag.AlignHCenter), caption)
        p.setPen(NOTE)
        p.setFont(fonts[1])
        trip = rig.loco.trip
        motion = rig.loco.pose_motion(rig.clock.now)
        status = f"moving: {trip.purpose}, {motion.phase}" if trip and motion else "still"
        roll = motion.roll if motion is not None else rig.loco.roll
        note = (
            f"{status}   |   roll {roll:+.2f} rad"
            "   |   seam ticks drawn by this demo (the renderer draws roll in Phase 5A)"
            "   |   dashed mark: resting place"
        )
        p.drawText(QRect(0, MENU_BAR + 54, w, 24), int(Qt.AlignmentFlag.AlignHCenter), note)
    finally:
        p.end()
    return canvas


@contextmanager
def mock_screen(clock: VirtualClock) -> Iterator[None]:
    """Point the overlay at the virtual clock and the mock screen."""
    real_time: Any = overlay_module.time  # type: ignore[attr-defined]
    areas, primary = overlay_module.available_areas, overlay_module.primary_area
    overlay_module.time = clock  # type: ignore[attr-defined, assignment]
    overlay_module.available_areas = lambda: [AREA]
    overlay_module.primary_area = lambda: AREA
    try:
        yield
    finally:
        overlay_module.time = real_time  # type: ignore[attr-defined]
        overlay_module.available_areas, overlay_module.primary_area = areas, primary


def reset_between_scenes(rig: Rig, fps: int) -> None:
    """Unrecorded: let anything still moving finish, wake up if paused, roll
    home, and let the explore cooldown pass."""
    for _ in range(fps * 2):
        rig.step(1.0 / fps)
    if rig.model.paused:
        pause(False)(rig)
    rig.overlay.return_home()
    for _ in range(fps * 6):
        rig.step(1.0 / fps)
    rig.clock.now += 400.0
    rig.overlay.sync()


def play(
    rig: Rig, writer: cv2.VideoWriter, fps: int, stills: Path | None
) -> tuple[int, list[str], list[tuple[int, int]]]:
    font, small = QFont(), QFont()
    font.setPixelSize(20)
    small.setPixelSize(12)
    frames, saved = 0, []
    positions: list[tuple[int, int]] = []
    for scene in SCENARIO:
        if scene.action is not None:
            scene.action(rig)
        events = sorted(scene.events, key=lambda e: e[0])
        shots = {round(at * fps): stem for at, stem in scene.stills}
        for i in range(round(scene.seconds * fps)):
            while events and events[0][0] * fps <= i:
                events.pop(0)[1](rig)
            image = compose(rig, scene.caption, (font, small))
            writer.write(to_bgr(image))
            positions.append((rig.overlay.x(), rig.overlay.y()))
            if stills is not None and i in shots:
                path = stills / f"{shots[i]}.png"
                image.save(str(path))
                saved.append(str(path))
            frames += 1
            rig.step(1.0 / fps)
        reset_between_scenes(rig, fps)
    return frames, saved, positions


def record(out: Path, *, fps: int, seed: int | None, stills: Path | None) -> dict[str, Any]:
    QApplication.instance() or QApplication(sys.argv[:1])
    clock = VirtualClock()
    out.parent.mkdir(parents=True, exist_ok=True)
    if stills is not None:
        stills.mkdir(parents=True, exist_ok=True)
    with mock_screen(clock):
        if seed is None:
            seed = find_seed(clock, frozenset({"hop", "turn"}))
        rig = make_rig(clock, seed)
        writer = cv2.VideoWriter(str(out), cv2.VideoWriter.fourcc(*"mp4v"), float(fps), SIZE)
        if not writer.isOpened():
            raise RuntimeError(f"OpenCV cannot write {out}")
        try:
            frames, saved, positions = play(rig, writer, fps, stills)
        finally:
            writer.release()
            rig.overlay.shutdown()
    xs = [x for x, _ in positions]
    return {
        "path": str(out),
        "frames": frames,
        "fps": fps,
        "seconds": round(frames / fps, 2),
        "seed": seed,
        "bytes": out.stat().st_size if out.exists() else 0,
        "x_range": (min(xs), max(xs)),
        "rows": sorted({y for _, y in positions}),
        "area": AREA,
        "stills": saved,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path, help="output .mp4 path")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--seed", type=int, help="model seed (default: first that hops and turns)")
    ap.add_argument("--stills", type=Path, help="also save PNG stills here")
    ap.add_argument("--h264", action="store_true", help="re-encode with ffmpeg (H.264)")
    args = ap.parse_args()
    result = record(args.out, fps=args.fps, seed=args.seed, stills=args.stills)
    if args.h264 and to_h264(args.out):
        result["bytes"] = args.out.stat().st_size
        result["codec"] = "h264"
    for key, value in result.items():
        if key != "stills":
            print(f"{key}: {value}")
    for path in result["stills"]:
        print("still:", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
