"""Render the character expression preview sheets offscreen.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/render_expression_sheet.py
            [--out DIR] [--height 120] [--background light|dark]

Writes PNGs to DIR (default ``measurements/preview``):

  expressions_1x.png   12 expressions (rows) x 4 skins (columns) at the normal
                       desktop size (window 102 x 120 logical px, 1x pixels)
  expressions_2x.png   the same at a device pixel ratio of 2 (Retina)
  roll_strip.png       every skin at several roll angles, face upright (2x)
  blink_strip.png      every expression with the blink layer at 0, 0.6 and
                       1 closure, for two skins (2x)
  mapping.png          what the real renderer draws for each character state
                       and ambient behaviour (the behaviour -> expression map)

Only the character is drawn, into an offscreen image: no window, no screen,
no camera. Everything is deterministic (no clock, no randomness).
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from moyena.app import create_qt_app
from moyena.appearance.expressions import (
    BEHAVIOUR_EXPRESSIONS,
    FACES,
    Expression,
    expression_for,
)
from moyena.appearance.schema import Face
from moyena.appearance.skins import BLOBS, SKINS
from moyena.character.ambient import AmbientView
from moyena.character.pose import Pose
from moyena.core.events import CharacterState
from moyena.ui.overlay import WIDTH_RATIO
from moyena.ui.renderer import CharacterRenderer

BACKGROUNDS = {"light": QColor(236, 239, 244), "dark": QColor(40, 44, 52)}
LABEL_W = 96
HEADER_H = 26

Cell = Callable[[QPainter, float, float], None]


def text_colour(bg: QColor) -> QColor:
    return QColor(30, 34, 42) if bg.lightness() > 128 else QColor(225, 228, 235)


def sheet(
    path: Path,
    rows: list[tuple[str, list[Cell]]],
    columns: list[str],
    *,
    cell_w: int,
    cell_h: int,
    scale: int,
    background: QColor,
    title: str,
) -> None:
    """Draw a grid of cells, each a character drawn by a callback in logical
    coordinates (cell_w x cell_h), at ``scale`` device pixels per logical one."""
    width = LABEL_W + cell_w * len(columns)
    height = HEADER_H * 2 + cell_h * len(rows)
    image = QImage(width * scale, height * scale, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(background)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        ink = text_colour(background)
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(ink)
        painter.drawText(QRectF(6, 0, width - 12, HEADER_H), Qt.AlignmentFlag.AlignVCenter, title)
        font.setBold(False)
        font.setPixelSize(11)
        painter.setFont(font)
        for c, name in enumerate(columns):
            box = QRectF(LABEL_W + c * cell_w, HEADER_H, cell_w, HEADER_H)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, name)
        for r, (label, cells) in enumerate(rows):
            y = HEADER_H * 2 + r * cell_h
            painter.setPen(ink)
            painter.drawText(
                QRectF(6, y, LABEL_W - 8, cell_h),
                Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
                label,
            )
            for c, draw in enumerate(cells):
                painter.save()
                painter.translate(LABEL_W + c * cell_w, y)
                painter.setClipRect(QRectF(0, 0, cell_w, cell_h))
                draw(painter, cell_w, cell_h)
                painter.restore()
    finally:
        painter.end()
    image.save(str(path))
    print(f"wrote {path} ({image.width()} x {image.height()} px)")


def character(
    renderer: CharacterRenderer, face: Face, *, pose: Pose | None = None, closure: float = 0.0
) -> Cell:
    """A cell drawing one character window (WIDTH_RATIO x height) centred in it."""

    def draw(painter: QPainter, cw: float, ch: float) -> None:
        h = ch - 8.0
        w = round(h * WIDTH_RATIO)
        painter.translate((cw - w) / 2.0, 4.0)
        renderer.draw(painter, w, h, pose or Pose(0.0, 1.0, "open"), face, closure=closure)

    return draw


def painted(renderer: CharacterRenderer, state: CharacterState, **kw: object) -> Cell:
    """A cell drawn by the full renderer pipeline (no blending: an icon-style call)."""

    def draw(painter: QPainter, cw: float, ch: float) -> None:
        h = ch - 8.0
        w = round(h * WIDTH_RATIO)
        painter.translate((cw - w) / 2.0, 4.0)
        renderer.paint(painter, w, h, state, t=1.0, **kw)  # type: ignore[arg-type]

    return draw


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path("measurements/preview"))
    ap.add_argument("--height", type=int, default=120, help="window height in logical px")
    ap.add_argument("--background", choices=tuple(BACKGROUNDS), default="light")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    create_qt_app([])
    bg = BACKGROUNDS[args.background]
    suffix = "" if args.background == "light" else "_dark"
    renderers = {
        name: CharacterRenderer(skin, seed=1) for name, skin in SKINS.items() if name in BLOBS
    }
    skins = list(BLOBS)
    cell_h = args.height + 8
    cell_w = round(args.height * WIDTH_RATIO) + 14

    rows = [(e.value, [character(renderers[s], FACES[e]) for s in skins]) for e in Expression]
    for scale in (1, 2):
        sheet(
            args.out / f"expressions_{scale}x{suffix}.png",
            rows,
            [SKINS[s].name for s in skins],
            cell_w=cell_w,
            cell_h=cell_h,
            scale=scale,
            background=bg,
            title=f"Expressions x skins, window {cell_w - 14} x {args.height} px, {scale}x pixels",
        )

    angles = (0, 30, 90, 180, 270)
    roll_rows = []
    for s in skins:
        cells = [
            character(
                renderers[s],
                FACES[Expression.NEUTRAL],
                pose=Pose(0.0, 1.0, "open", look=0.6, roll=math.radians(a)),
            )
            for a in angles
        ]
        cells.append(
            character(
                renderers[s],
                FACES[Expression.EXCITED],
                pose=Pose(0.0, 1.0, "open", look=0.6, roll=math.radians(135)),
            )
        )
        roll_rows.append((SKINS[s].name, cells))
    sheet(
        args.out / f"roll_strip{suffix}.png",
        roll_rows,
        [f"roll {a} deg" for a in angles] + ["excited, 135"],
        cell_w=cell_w,
        cell_h=cell_h,
        scale=2,
        background=bg,
        title="Roll: texture, gloss and pattern turn; the face stays upright (look 0.6)",
    )

    closures = (0.0, 0.6, 1.0)
    blink_skins = ("classic", "jelly_mochi")
    blink_rows = [
        (
            e.value,
            [character(renderers[s], FACES[e], closure=c) for s in blink_skins for c in closures],
        )
        for e in Expression
    ]
    sheet(
        args.out / f"blink_strip{suffix}.png",
        blink_rows,
        [f"{SKINS[s].name[:7]} {c:g}" for s in blink_skins for c in closures],
        cell_w=cell_w,
        cell_h=cell_h,
        scale=2,
        background=bg,
        title="Blink layer over each expression: lid closure 0, 0.6, 1",
    )

    st = CharacterState
    cases: list[tuple[str, CharacterState, dict[str, object]]] = [
        ("idle: breathe", st.IDLE, {"ambient": AmbientView("breathe", 0.5, False)}),
    ]
    progress = {"look_around": 0.25, "hop": 0.3, "arrive": 0.3, "doze": 0.5, "stretch": 0.5}
    for behaviour in BEHAVIOUR_EXPRESSIONS:
        if behaviour in ("breathe", "blink"):
            continue
        view = AmbientView(behaviour, progress.get(behaviour, 0.5), False)
        cases.append((f"idle: {behaviour}", st.IDLE, {"ambient": view}))
    cases += [
        ("click (start)", st.REACTING, {"reaction_progress": 0.1}),
        ("click (later)", st.REACTING, {"reaction_progress": 0.6}),
        ("drag", st.DRAGGING, {}),
        ("greeting", st.GREETING, {"reaction_progress": 0.3}),
        ("break offer", st.SUGGESTING_BREAK, {}),
        ("paused", st.SLEEPING, {}),
    ]
    mapping_rows = []
    for label, state, kw in cases:
        ambient = kw.get("ambient")
        current = ambient.id if isinstance(ambient, AmbientView) else None
        progress_value = kw.get("reaction_progress", 0.0)
        assert isinstance(progress_value, float)
        expression = expression_for(state, current, progress_value)
        mapping_rows.append(
            (
                f"{label}\n-> {expression.value}",
                [painted(renderers[s], state, **kw) for s in skins],
            )
        )
    sheet(
        args.out / f"mapping{suffix}.png",
        mapping_rows,
        [SKINS[s].name for s in skins],
        cell_w=cell_w,
        cell_h=cell_h,
        scale=2,
        background=bg,
        title="Character state / behaviour -> expression, drawn by the full renderer",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
