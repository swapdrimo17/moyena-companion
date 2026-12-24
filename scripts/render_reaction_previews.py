"""Render Moyena's reactions around the speech bubble (Phase 5C.2) for review,
and measure what they cost.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/render_reaction_previews.py OUT_DIR
            [--skin jelly_mochi] [--no-video] [--measure]

Every frame is drawn by the real ``CharacterRenderer`` (pose and expression
blends, blinking, the reaction layer) at the character's real window size
(102 x 120 logical pixels), at 1x and at 2x device pixel ratio. Nothing is
enlarged. Time is a fake clock, so the frames are the same on every run.
The backgrounds are flat synthetic colours (a light and a dark desktop).

Four scenes, each in normal, calm and Reduce Motion:

* ``wind-up``: Moyena is idle, a check-in starts and it winds up; the line's
  expression (curious) arrives with the bubble, ``WIND_UP_LEAD`` later.
* ``take-a-break``, ``still-working``, ``quiet-time``: Moyena waits in a
  check-in, the user answers, the click's REACTING starts and the answer's
  reaction plays, with the acknowledgement's expression.

Writes, into OUT_DIR:

* ``strip-<scene>@1x.png`` / ``@2x.png``: one frame every 33 ms through the
  reaction, rows normal / calm / reduced on light and dark.
* ``compare@1x.mp4`` / ``@2x.mp4`` (needs ffmpeg): all four scenes in a row,
  normal / calm / reduced side by side, light above dark, 60 fps.
  ``compare-slow@2x.mp4`` is the same at quarter speed.
* ``hit-rect@4x.png``: the widest moment of each reaction with the click
  area (``hit_rect``, red) the bubble keeps clear of, enlarged 4x.
* with ``--measure``: ``cost.json``, paints per reaction in a real overlay
  window and the average paint time at 1x and 2x.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEventLoop, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication

import moyena.ui.overlay as overlay_module
from moyena.appearance.expressions import Expression
from moyena.appearance.skins import skin_named
from moyena.character.movement import Point, Rect
from moyena.character.reactions import (
    CharacterReactions,
    Motion,
    ReactionKind,
    duration,
)
from moyena.character.state import CharacterModel
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState
from moyena.ui.overlay import OverlayWindow
from moyena.ui.renderer import CharacterRenderer

S = CharacterState
W, H = 102, 120  # the character's window at the default height
LEAD_IN = 0.25  # seconds at rest before the reaction
HOLD = 0.45  # seconds after it
REACTING_SECONDS = 1.2  # config.reaction_seconds: the REACTING after an answer
FPS = 60
BACKGROUNDS = {"light": QColor(236, 232, 224), "dark": QColor(32, 34, 40)}
INK = {"light": QColor(70, 60, 52), "dark": QColor(225, 220, 210)}
MOTIONS = (Motion.NORMAL, Motion.CALM, Motion.REDUCED)


@dataclass(frozen=True, slots=True)
class Scene:
    name: str
    title: str
    kind: ReactionKind
    before: CharacterState
    after: CharacterState
    before_face: Expression | None  # speech_expression before the reaction
    after_face: Expression | None  # ... and after it (the line's, or the ack's)

    @property
    def length(self) -> float:
        return LEAD_IN + duration(self.kind, Motion.NORMAL) + HOLD


SCENES = (
    Scene("wind-up", "Wind-up, then a check-in", ReactionKind.WIND_UP, S.IDLE, S.CHECKING_IN,
          None, Expression.CURIOUS),
    Scene("take-a-break", "“Take a break”", ReactionKind.HAPPY_HOP, S.SUGGESTING_BREAK,
          S.REACTING, Expression.CURIOUS, Expression.HAPPY),
    Scene("still-working", "“Still working”", ReactionKind.NOD, S.CHECKING_IN,
          S.REACTING, Expression.CURIOUS, Expression.HAPPY),
    Scene("quiet-time", "“Quiet time”", ReactionKind.SETTLE, S.CHECKING_IN, S.REACTING,
          Expression.CURIOUS, Expression.SLEEPY),
)  # fmt: skip


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Actor:
    """One renderer playing one scene in one motion variant, frame by frame
    (time only moves forward, as on screen)."""

    T0 = 1.0  # scene time 0 in renderer time (clear of the plain idle blink at 0)

    def __init__(self, scene: Scene, motion: Motion, skin: str) -> None:
        self.scene = scene
        self.motion = motion
        self.clock = FakeClock()
        self.renderer = CharacterRenderer(skin_named(skin), seed=11)
        self.renderer.reactions = CharacterReactions(self.clock)
        self.renderer.set_motion_preferences(
            calm=motion is Motion.CALM, reduced=motion is Motion.REDUCED
        )
        self.played = False
        self.lead = 0.0

    def draw(self, painter: QPainter, t: float) -> None:
        """Moyena at scene time ``t``, in a 102 x 120 box at the painter's origin."""
        sc = self.scene
        self.clock.now = t
        if t >= LEAD_IN and not self.played:
            self.played = True
            if sc.kind is ReactionKind.WIND_UP:
                self.lead = self.renderer.reactions.wind_up()
            else:
                self.renderer.reactions.play(sc.kind)
        after = t >= LEAD_IN
        face = sc.after_face if t >= LEAD_IN + self.lead else sc.before_face
        if sc.kind is ReactionKind.WIND_UP and not after:
            face = None
        self.renderer.speech_expression = face
        state = sc.after if after else sc.before
        progress = 0.0
        if state is S.REACTING:
            progress = min((t - LEAD_IN) / REACTING_SECONDS, 1.0)
            if progress >= 1.0:
                state = S.IDLE
        key = 1 if not after else (2 if state is not S.IDLE else 3)
        self.renderer.paint(
            painter, W, H, state, t=self.T0 + t, reaction_progress=progress, key=key
        )


def new_image(width: int, height: int, scale: float) -> QImage:
    img = QImage(round(width * scale), round(height * scale), QImage.Format.Format_RGB32)
    img.setDevicePixelRatio(scale)
    return img


def label(painter: QPainter, rect: QRectF, text: str, color: QColor, size: int = 11) -> None:
    font = QFont()
    font.setPixelSize(size)
    painter.setFont(font)
    painter.setPen(color)
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), text)


# -- strips --------------------------------------------------------------------------------


def strip(scene: Scene, skin: str, scale: float) -> QImage:
    step = 1.0 / 30.0
    start = LEAD_IN - 2 * step
    count = round((duration(scene.kind, Motion.NORMAL) + 0.2) / step) + 3
    cell_w, cell_h, left, top = W + 4, H + 4, 86, 22
    rows = [(m, bg) for m in MOTIONS for bg in BACKGROUNDS]
    img = new_image(left + count * cell_w, top + len(rows) * cell_h, scale)
    img.fill(QColor(250, 248, 244))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    for i in range(count):
        ms = round((start + i * step - LEAD_IN) * 1000)
        label(p, QRectF(left + i * cell_w, 2, cell_w, top - 4), f"{ms} ms", QColor(90, 80, 70))
    for r, (motion, bg) in enumerate(rows):
        y = top + r * cell_h
        label(p, QRectF(2, y, left - 6, cell_h), f"{motion.value}\n{bg}", QColor(60, 52, 46), 12)
        actor = Actor(scene, motion, skin)
        t = 0.0
        frame = 0
        while frame < count:  # run at 60 fps so the blends see real frame steps
            due = start + frame * step
            if t + 1e-9 >= due:
                x = left + frame * cell_w
                p.fillRect(QRectF(x, y, cell_w - 2, cell_h - 2), BACKGROUNDS[bg])
                p.save()
                p.translate(x + 1, y + 1)
                actor.draw(p, due)
                p.restore()
                frame += 1
            else:
                scratch = new_image(W, H, scale)
                sp = QPainter(scratch)
                actor.draw(sp, t)
                sp.end()
            t += 1.0 / FPS
    p.end()
    return img


# -- video -----------------------------------------------------------------------------------


def video_frames(skin: str, scale: float, slow: float = 1.0) -> Iterator[QImage]:
    """Normal / calm / reduced side by side, light above dark, scene by scene."""
    col_w, row_h, head, gap = 150, 150, 40, 6
    width = len(MOTIONS) * col_w + (len(MOTIONS) + 1) * gap
    height = head + 2 * row_h + 3 * gap
    width += width % 2
    height += height % 2
    for scene in SCENES:
        actors = {(m, bg): Actor(scene, m, skin) for m in MOTIONS for bg in BACKGROUNDS}
        n = round(scene.length * FPS * slow)
        for i in range(n):
            t = i / (FPS * slow)
            img = new_image(width, height, scale)
            img.fill(QColor(250, 248, 244))
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            title = scene.title + ("  (quarter speed)" if slow > 1 else "")
            label(p, QRectF(0, 2, width, 18), title, QColor(50, 44, 40), 13)
            for c, motion in enumerate(MOTIONS):
                x = gap + c * (col_w + gap)
                label(p, QRectF(x, 20, col_w, 18), motion.value, QColor(90, 80, 70))
                for r, bg in enumerate(BACKGROUNDS):
                    y = head + gap + r * (row_h + gap)
                    p.fillRect(QRectF(x, y, col_w, row_h), BACKGROUNDS[bg])
                    p.save()
                    p.translate(x + (col_w - W) / 2, y + (row_h - H) / 2 + 8)
                    actors[(motion, bg)].draw(p, t)
                    p.restore()
            p.end()
            yield img


def write_video(path: Path, frames: Iterator[QImage]) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        print("ffmpeg not found: no video", file=sys.stderr)
        return False
    first = next(frames)
    w, h = first.width(), first.height()
    cmd = [
        ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgra",
        "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-crf", "16", "-movflags", "+faststart", str(path),
    ]  # fmt: skip
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    for img in chain((first,), frames):
        rgb = img.convertToFormat(QImage.Format.Format_ARGB32)
        proc.stdin.write(bytes(rgb.constBits()))
    proc.stdin.close()
    return proc.wait() == 0


# -- the click area ---------------------------------------------------------------------------


def hit_rect_sheet(skin: str) -> QImage:
    """Each reaction at its widest (normal), with ``hit_rect`` in red."""
    zoom = 4.0
    img = new_image(len(SCENES) * (W + 8) + 8, H + 30, zoom)
    img.fill(QColor(250, 248, 244))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for i, scene in enumerate(SCENES):
        widest, at = 0.0, 0.0
        probe = Actor(scene, Motion.NORMAL, skin)
        t = 0.0
        while t < scene.length:
            scratch = new_image(W, H, 1.0)
            sp = QPainter(scratch)
            probe.draw(sp, t)
            sp.end()
            pose = probe.renderer.pose_drawn
            if pose is not None and pose.squash > widest:
                widest, at = pose.squash, t
            t += 1.0 / FPS
        actor = Actor(scene, Motion.NORMAL, skin)
        x = 8 + i * (W + 8)
        t = 0.0
        while t <= at + 1e-9:
            scratch = new_image(W, H, 1.0)
            sp = QPainter(scratch)
            actor.draw(sp, t)
            sp.end()
            t += 1.0 / FPS
        p.fillRect(QRectF(x, 8, W, H), BACKGROUNDS["light"])
        p.save()
        p.translate(x, 8)
        actor.clock.now = at
        actor.draw(p, at)
        p.setPen(QPen(QColor(220, 40, 40), 0.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(actor.renderer.hit_rect(W, H))
        p.restore()
        label(p, QRectF(x, H + 9, W, 20), f"{scene.name} {at * 1000 - LEAD_IN * 1000:.0f} ms",
              QColor(60, 52, 46), 9)  # fmt: skip
    p.end()
    return img


# -- cost -------------------------------------------------------------------------------------


def run_for(seconds: float) -> None:
    loop = QEventLoop()
    QTimer.singleShot(round(seconds * 1000), loop.quit)
    loop.exec()


def measure(skin: str) -> dict[str, object]:
    """Paints per reaction in a real overlay (real event loop and timers,
    60 fps active, 24 fps idle) and the average ``renderer.paint`` time."""
    screen = Rect(0, 25, 1440, 875)
    overlay_module.available_areas = lambda: [screen]
    overlay_module.primary_area = lambda: screen
    out: dict[str, object] = {}
    for scene in SCENES:
        for motion in MOTIONS:
            model = CharacterModel(EventBus(), ambient=False)
            renderer = CharacterRenderer(skin_named(skin))
            renderer.set_motion_preferences(
                calm=motion is Motion.CALM, reduced=motion is Motion.REDUCED
            )
            stamps: list[float] = []
            real = renderer.paint

            def counting(
                *a: object, _real: object = real, _stamps: list[float] = stamps, **k: object
            ) -> None:
                _stamps.append(time.perf_counter())
                _real(*a, **k)  # type: ignore[operator]

            renderer.paint = counting  # type: ignore[method-assign]
            window = OverlayWindow(model, renderer, height=H, idle_fps=24, active_fps=60)
            window.place(Point(600, 500))
            window.show()
            window.set_animating(True)
            if scene.kind is ReactionKind.WIND_UP:
                model.check_in()
            else:
                model.check_in()
                window.sync()
                model.answer()  # REACTING: already 60 fps for its 1.2 s
            window.sync()
            run_for(0.3)
            stamps.clear()
            start = time.perf_counter()
            renderer.reactions.play(scene.kind)
            while renderer.reactions.active():
                QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
            ran = time.perf_counter() - start
            during = len(stamps)
            stamps.clear()
            run_for(1.0)
            after = len(stamps)
            window.shutdown()
            out[f"{scene.name}/{motion.value}"] = {
                "reaction_ms": round(ran * 1000),
                "paints_during": during,
                "paints_in_the_next_second": after,
                "state_during": "CHECKING_IN" if scene.kind is ReactionKind.WIND_UP else "REACTING",
            }
    out["paint_ms"] = paint_cost(skin)
    return out


def paint_cost(skin: str) -> dict[str, dict[str, float]]:
    """Average ``renderer.paint`` into a window-sized image, with and without
    a reaction (the reaction's frames are composed on every paint)."""
    result: dict[str, dict[str, float]] = {}
    for scale in (1.0, 2.0):
        for name, kind in (("idle", None), ("wind-up", ReactionKind.WIND_UP),
                           ("take-a-break", ReactionKind.HAPPY_HOP)):  # fmt: skip
            clock = FakeClock()
            r = CharacterRenderer(skin_named(skin), seed=1)
            r.reactions = CharacterReactions(clock)
            img = QImage(
                round(W * scale), round(H * scale), QImage.Format.Format_ARGB32_Premultiplied
            )
            img.setDevicePixelRatio(scale)
            times = []
            for rep in range(5):
                if kind is not None:
                    clock.now = 0.0
                    r.reactions.play(kind)
                for i in range(26):  # ~0.44 s at 60 fps
                    clock.now = i / 60.0
                    img.fill(0)
                    p = QPainter(img)
                    t0 = time.perf_counter()
                    r.paint(p, W, H, S.CHECKING_IN, t=10.0 + rep + i / 60.0, key=1)
                    times.append((time.perf_counter() - t0) * 1000)
                    p.end()
            result[f"{name}@{scale:g}x"] = {
                "mean": round(statistics.mean(times), 3),
                "median": round(statistics.median(times), 3),
            }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--skin", default="jelly_mochi")
    parser.add_argument("--no-video", action="store_true")
    parser.add_argument("--measure", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    for scene in SCENES:
        for scale in (1.0, 2.0):
            path = out / f"strip-{scene.name}@{scale:g}x.png"
            strip(scene, args.skin, scale).save(str(path))
            print(path)
    hit_rect_sheet(args.skin).save(str(out / "hit-rect@4x.png"))
    if not args.no_video:
        for scale in (1.0, 2.0):
            path = out / f"compare@{scale:g}x.mp4"
            if write_video(path, video_frames(args.skin, scale)):
                print(path)
        path = out / "compare-slow@2x.mp4"
        if write_video(path, video_frames(args.skin, 2.0, slow=4.0)):
            print(path)
    if args.measure:
        cost = measure(args.skin)
        (out / "cost.json").write_text(json.dumps(cost, indent=2) + "\n")
        print(json.dumps(cost, indent=2))


if __name__ == "__main__":
    main()
