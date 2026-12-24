"""FOLD's activities, for review: a film, a sheet, and her beside the reference.

    uv run python scripts/render_fold_previews.py OUT [--only 15,37] [--reference CLIPS] [--seed 5]

Writes into OUT:

  fold-activities.mp4 one unbroken take: she stands idle, plays each activity and
                      goes back to standing, so the moments between are there too.
                      Large on the left, at her desktop size on the right.
  fold-activities.png the pose that says each of them best.
  fold-compare.mp4    with --reference: each reference clip beside her own playing
                      of it. They start together; hers is played, not copied, so
                      the timing within is not the same.
  fold-compare.png    with --reference: the pose that says it best, from both.

CLIPS is the folder of the supplied reference GIFs (``01-Hello-there.gif`` ...),
which are not part of this repository. Everything is drawn into images by the
renderer the app uses, on a clock of its own: no window, screen or camera.
Needs ffmpeg. ``--only`` takes the numbers of the reference sheet, in that order.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QImageReader, QPainter
from render_reaction_previews import FPS, write_video

from moyena.app import create_qt_app
from moyena.appearance.skins import SKINS
from moyena.character.ambient import AmbientView
from moyena.character.fold.activities import Activity, implemented
from moyena.core.events import CharacterState
from moyena.ui.renderer import CharacterRenderer

PAPER, INK, FAINT = QColor("#e9e4da"), QColor("#3a332e"), QColor("#8b8177")
SIZE = (1280, 720)
WINDOW = (138, 150)  # her window at the default height setting
IDLE_FIRST, BETWEEN = 3.0, 1.8  # seconds of doing nothing
# Long clips are played short: she would sit at her laptop for minutes.
LENGTHS = {
    "fold_typing_away": 60.0,
    "fold_watching_along": 60.0,
    "fold_page_turn": 24.0,
    "fold_fast_asleep": 28.0,
    "fold_pencil_notes": 26.0,
    "fold_tea_break": 24.0,
    "fold_headphones": 30.0,
}
REFERENCE_SECONDS = 4.8


@dataclass(frozen=True, slots=True)
class Part:
    title: str
    note: str
    start: float
    end: float
    behaviour: str | None = None


def programme(shown: tuple[Activity, ...]) -> list[Part]:
    parts = [Part("Natural idle and breathing", "nothing asked of her", 0.0, IDLE_FIRST)]
    for a in shown:
        assert a.record is not None
        length = LENGTHS.get(a.id, sum(a.record.duration) / 2.0)
        start = parts[-1].end
        parts.append(Part(a.name, f"{a.group}, no. {a.number}", start, start + length, a.id))
        parts.append(Part("", "between activities", start + length, start + length + BETWEEN))
    return parts


class Performer:
    """The app's renderer, told what the ambient director would tell it."""

    def __init__(self, seed: int) -> None:
        self.renderer = CharacterRenderer(SKINS["fold"], seed=seed)

    def paint(self, painter: QPainter, size: tuple[float, float], t: float, part: Part) -> None:
        view = None
        if part.behaviour is not None:
            length = part.end - part.start
            view = AmbientView(part.behaviour, (t - part.start) / length, False, length)
        self.renderer.paint(
            painter, *size, CharacterState.IDLE, t=t, ambient=view, key=(part.start,)
        )


def text(p: QPainter, box: tuple[float, ...], words: str, px: int, colour: QColor = INK) -> None:
    font = QFont("Helvetica Neue")
    font.setStyleHint(QFont.StyleHint.SansSerif)
    font.setPixelSize(px)
    p.setFont(font)
    p.setPen(colour)
    p.drawText(QRectF(*box), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, words)


def canvas(width: int, height: int) -> tuple[QImage, QPainter]:
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(PAPER)
    painter = QPainter(image)
    painter.setRenderHints(
        QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform, True
    )
    return image, painter


def film(shown: tuple[Activity, ...], seed: int) -> Iterator[QImage]:
    parts = programme(shown)
    big, small = Performer(seed), Performer(seed)
    for i in range(round(parts[-1].end * FPS)):
        t = i / FPS
        part = next(p for p in parts if t < p.end or p is parts[-1])
        image, p = canvas(*SIZE)
        p.save()
        p.translate(110, 60)
        big.paint(p, (WINDOW[0] * 4.0, WINDOW[1] * 4.0), t, part)
        p.restore()
        text(p, (760, 150, 480, 60), part.title or "...", 34)
        text(p, (760, 200, 480, 40), part.note, 20, FAINT)
        text(p, (760, 650, 480, 30), "at desktop size", 16, FAINT)
        p.translate(760, 480)
        small.paint(p, WINDOW, t, part)
        p.end()
        yield image


# -- beside the reference ----------------------------------------------------------------


def reference_frames(folder: Path, number: int) -> list[QImage]:
    path = next(folder.glob(f"{number:02d}-*.gif"))
    reader, frames = QImageReader(str(path)), []
    while (frame := reader.read()) and not frame.isNull():
        frames.append(frame.convertToFormat(QImage.Format.Format_ARGB32))
    return frames


def compared(shown: tuple[Activity, ...], folder: Path, seed: int) -> Iterator[QImage]:
    for a in shown:
        assert a.record is not None
        frames = reference_frames(folder, a.number)
        length = max(LENGTHS.get(a.id, sum(a.record.duration) / 2.0) / 2.0, REFERENCE_SECONDS)
        whole = LENGTHS.get(a.id, sum(a.record.duration) / 2.0)
        her = Performer(seed)
        for i in range(round(length * FPS)):
            t = i / FPS
            image, p = canvas(1280, 720)
            text(p, (60, 36, 700, 50), f"{a.number}. {a.name}", 30)
            text(p, (60, 80, 500, 30), "reference", 20, FAINT)
            text(p, (690, 80, 500, 30), "Moyena", 20, FAINT)
            at = int(t / REFERENCE_SECONDS * len(frames)) % len(frames)
            p.drawImage(QRectF(40, 110, 560, 560), frames[at])
            p.translate(660, 110)
            playing = Part(a.name, "", 0.0, whole, a.id) if t < whole else Part("", "", whole, 99.0)
            her.paint(p, (WINDOW[0] * 3.733, 560), t, playing)
            p.end()
            yield image


# Her clips are timed differently from the supplied ones, so a leap at its height
# is found at another moment there. The rest compare at the same share of the clip.
REFERENCE_FRAMES = {7: 20, 24: 24}


def sheet(shown: tuple[Activity, ...], seed: int, columns: int = 8) -> QImage:
    """Her best moment in each activity."""
    w, h = 276, 336
    image, p = canvas(columns * w, -(-len(shown) // columns) * h)
    for i, a in enumerate(shown):
        x, y = i % columns * w, i // columns * h
        p.save()
        p.translate(x, y)
        at_key(a, seed, p, (w, 300))
        p.restore()
        text(p, (x + 16, y + 304, w, 30), f"{a.number:02d}  {a.name}", 17)
    p.end()
    return image


def at_key(a: Activity, seed: int, p: QPainter, size: tuple[float, float]) -> None:
    assert a.record is not None
    whole = LENGTHS.get(a.id, sum(a.record.duration) / 2.0)
    her, part = Performer(seed), Part(a.name, "", 0.0, whole, a.id)
    scratch, sp = canvas(10, 10)
    for i in range(round(a.key * whole * FPS)):
        her.paint(sp, WINDOW, i / FPS, part)
    sp.end()
    del scratch
    her.paint(p, size, a.key * whole, part)


def key_poses(shown: tuple[Activity, ...], folder: Path, seed: int) -> QImage:
    """One row from the reference, one from her."""
    cell = 300
    image, p = canvas(cell * len(shown) + 40, 2 * cell + 130)
    text(p, (30, 14, 400, 30), "Reference", 22)
    text(p, (30, 64 + cell, 400, 30), "Moyena", 22)
    for column, a in enumerate(shown):
        assert a.record is not None
        frames = reference_frames(folder, a.number)
        x = 20 + column * cell
        at = REFERENCE_FRAMES.get(a.number, round(a.key * (len(frames) - 1)))
        p.drawImage(QRectF(x, 44, cell, cell), frames[at])
        p.save()
        p.translate(x + 12, 94 + cell)
        at_key(a, seed, p, (cell * 0.92, cell))
        p.restore()
        text(p, (x + 20, 2 * cell + 98, cell, 30), f"{a.number}. {a.name}", 20)
    p.end()
    return image


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("out", type=Path)
    ap.add_argument("--reference", type=Path, help="folder of the supplied reference GIFs")
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--only", default="", help="numbers of activities, in the order to show")
    args = ap.parse_args()
    by_number = {a.number: a for a in implemented()}
    shown = tuple(by_number[int(n)] for n in args.only.split(",") if n) or implemented()
    create_qt_app([])
    args.out.mkdir(parents=True, exist_ok=True)
    ok = write_video(args.out / "fold-activities.mp4", film(shown, args.seed))
    sheet(shown, args.seed).save(str(args.out / "fold-activities.png"))
    if args.reference is not None:
        shown = tuple(a for a in shown if a.number <= 36)  # the rest are ours
        key_poses(shown, args.reference, args.seed).save(str(args.out / "fold-compare.png"))
        ok = (
            write_video(args.out / "fold-compare.mp4", compared(shown, args.reference, args.seed))
            and ok
        )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
