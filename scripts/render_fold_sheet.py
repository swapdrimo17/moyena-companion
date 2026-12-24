"""FOLD from every side: her 360 degree character sheet.

    uv run python scripts/render_fold_sheet.py OUT

Writes OUT/fold-360.png: sixteen angles, a walk cycle, and her poses on the way
across the screen. Drawn by the painter the app uses, from the same skeleton.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import sys
from collections.abc import Sequence
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from moyena.app import create_qt_app
from moyena.character.fold.actor import Actor, Cue
from moyena.character.fold.pose import FoldFrame, FoldPose
from moyena.character.fold.skeleton import (
    ANKLE,
    SIDES,
    SOLE,
    FootGoal,
    rig_from_pose,
    turned,
)
from moyena.character.fold.stroll import LEAN, Ground, Stroll, plan_crossing
from moyena.character.movement import Point, Rect, Size
from moyena.core.events import CharacterState
from moyena.ui.fold_painter import FoldPainter, units

PAPER, INK, FAINT = QColor("#e9e4da"), QColor("#3a332e"), QColor("#8b8177")
WIDTH, MARGIN, COLUMNS = 3200, 80, 8
CELL = ((WIDTH - 2 * MARGIN) // COLUMNS, 440)
FIGURE = 400  # px, her window's height
ANGLES = tuple(i * 22.5 for i in range(16))
NAMES = {0: "front", 90: "right", 180: "back", 270: "left"}


def seen_from(yaw: float) -> FoldFrame:
    """Standing at ease, turned ``yaw`` degrees; 0 faces us."""
    facing = math.cos(math.radians(yaw))
    splay = 15.0 + (75.0 if facing > 0 else 45.0) * facing * facing
    feet = []
    for side in SIDES:
        x, z = turned(side * (13.0 + 6.0 * abs(facing)), 0.0, yaw)
        feet.append(FootGoal(x, SOLE - ANKLE, z, yaw + side * splay))
    own = rig_from_pose(FoldPose())
    rig = type(own)(yaw=yaw, feet=(feet[0], feet[1]), arms=own.arms)
    return FoldFrame(FoldPose(head=-5.0 * facing), rig=rig, head_yaw=yaw)


def crossing(seed: int = 4) -> Stroll:
    """One walk across a screen, as the app plans it."""
    area, size = Rect(0, 0, 1280, 800), Size(138, 150)
    here = Point(60, 650)
    ground = Ground(here, here, size, area, 8, units(size.height))
    walk = plan_crossing(ground, now=1.0, rng=random.Random(seed), purpose="sheet")
    assert walk is not None
    return walk


def played(walk: Stroll, times: Sequence[float], seed: int = 4) -> list[FoldFrame]:
    """Her frames at ``times`` of ``walk``, from the actor the app uses."""
    actor, out, i = Actor(seed), [], 0
    for n in range(int(max(times) * 60) + 2):
        t = n / 60.0
        now = walk.at(t) if t >= walk.start else None
        place = walk.x_start if now is None else now.left
        stride = None if now is None or now.done else now
        frame = actor.frame(
            Cue(t=t, state=CharacterState.IDLE, key=0, stride=stride, place=place / walk.scale)
        )
        while i < len(times) and t >= times[i]:
            out.append(frame)
            i += 1
    return out


def on_the_way(walk: Stroll) -> list[tuple[str, float]]:
    """The moments of a walk that an animator would draw first."""
    first, pause = walk.parts[0], walk.parts[1]
    assert first.walk is not None and pause.kind == LEAN
    leg = first.walk.legs[0]
    return [
        ("glance", first.start + 0.3),
        ("weight shifts", leg.begin - 0.02),
        ("sets off", leg.begin + 0.24),
        ("stops", leg.lands[-1] + 0.25),
        ("leans on the edge", pause.start + 1.7),
        ("thinks", pause.start + 3.2),
        ("or maybe", pause.end - 3.2),
        ("oh!", pause.end - 1.5),
    ]


def cycle(walk: Stroll) -> list[tuple[str, float]]:
    """Eight poses of one full step cycle in the middle of the walk."""
    steps = walk.parts[0].walk
    assert steps is not None
    lands = steps.legs[0].lands
    i = len(lands) // 2 // 2 * 2
    names = ("contact", "down", "passing", "up")
    out = []
    for a, b in ((lands[i], lands[i + 1]), (lands[i + 1], lands[i + 2])):
        out += [(name, a + (b - a) * q / 4.0) for q, name in enumerate(names)]
    return out


class Sheet:
    def __init__(self, rows: int) -> None:
        self.image = QImage(WIDTH, 260 + rows * CELL[1] + 3 * 96, QImage.Format.Format_RGB32)
        self.image.fill(PAPER)
        self.painter, self.fold, self.y = QPainter(self.image), FoldPainter(), MARGIN
        self.painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

    def text(self, rect: QRectF, text: str, px: int, *, colour: QColor, centred: bool) -> None:
        font = QFont("Inter")
        font.setPixelSize(px)
        font.setWeight(QFont.Weight.DemiBold if px > 30 else QFont.Weight.Medium)
        self.painter.setFont(font)
        self.painter.setPen(colour)
        across = Qt.AlignmentFlag.AlignHCenter if centred else Qt.AlignmentFlag.AlignLeft
        self.painter.drawText(rect, across | Qt.AlignmentFlag.AlignVCenter, text)

    def heading(self, text: str, px: int = 40) -> None:
        self.text(QRectF(MARGIN, self.y, WIDTH, px * 1.5), text, px, colour=INK, centred=False)
        self.y += round(px * 1.5) + 36

    def row(self, frames: Sequence[tuple[str, FoldFrame]]) -> None:
        wide = round(FIGURE * 0.92)
        for i, (name, frame) in enumerate(frames):
            left = MARGIN + i * CELL[0]
            self.painter.save()
            self.painter.translate(left + (CELL[0] - wide) / 2.0, self.y - 24)
            self.fold.draw(self.painter, wide, FIGURE, frame)
            self.painter.restore()
            label = QRectF(left, self.y + FIGURE - 26, CELL[0], 34)
            self.text(label, name, 24, colour=FAINT, centred=True)
        self.y += CELL[1]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else "")
    parser.add_argument("out", type=Path)
    out: Path = parser.parse_args(argv).out
    out.mkdir(parents=True, exist_ok=True)
    create_qt_app(sys.argv[:1])

    sheet, walk = Sheet(4), crossing()
    sheet.heading("FOLD, from every side", 72)
    turns = [(f"{a:g}°  {NAMES.get(round(a), '')}".strip(), seen_from(a)) for a in ANGLES]
    sheet.row(turns[:8])
    sheet.row(turns[8:])
    for title, moments in (("One step cycle", cycle(walk)), ("On her way", on_the_way(walk))):
        sheet.heading(title)
        frames = played(walk, [t for _, t in moments])
        sheet.row([(name, f) for (name, _), f in zip(moments, frames, strict=True)])
    sheet.painter.end()
    path = out / "fold-360.png"
    if not sheet.image.save(str(path)):
        print(f"could not write {path}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
