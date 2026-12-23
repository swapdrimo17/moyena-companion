"""Render the prop sheet offscreen: every activity prop on the real character.

Usage:  QT_QPA_PLATFORM=offscreen uv run python scripts/render_activity_sheet.py OUT.png
            [--background light|dark] [--scale 2] [--height 120] [--props tea,ball]
            [--skins jelly_mochi,classic] [--mitts body|cream] [--mirrored] [--seconds 14]

One row per prop, one column per moment of the clip (coming in, three moments
in the middle, going out), for each skin. The skins default to the one a new
config starts with and the classic fallback. The body only breathes and looks
at the prop; the behaviours' own movement is not part of this sheet.

Only the character is drawn, into an offscreen image: no window, no screen,
no camera. Everything is deterministic (no clock, no randomness).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from moyena.app import create_qt_app
from moyena.appearance.expressions import FACES, Expression
from moyena.appearance.skins import DEFAULT_SKIN, PREFERRED_SKIN, SKINS
from moyena.character.pose import Pose, breath
from moyena.ui.overlay import WIDTH_RATIO
from moyena.ui.props import PROP_IDS, draw_prop
from moyena.ui.renderer import CharacterRenderer

BACKGROUNDS = {"light": QColor(236, 239, 244), "dark": QColor(40, 44, 52)}
PROGRESS = (0.03, 0.2, 0.45, 0.7, 0.975)
LABEL_W, HEADER_H, GAP = 84, 24, 6
# Where she looks while the prop is out: a stand-in for the behaviours' gaze.
LOOKS = {
    "popcorn": 0.2,
    "tea": 0.2,
    "ball": 0.0,
    "bubbles": 0.5,
    "plant": 0.6,
    "paper_plane": 0.5,
    "sketch": -0.2,
    "telescope": 0.5,
    "clock": 0.6,
    "phone_chat": -0.2,
}


def draw_moment(
    painter: QPainter,
    renderer: CharacterRenderer,
    prop: str,
    *,
    width: float,
    height: float,
    progress: float,
    t: float,
    mirrored: bool = False,
    body_mitts: bool = False,
) -> None:
    """One frame, in the order the overlay uses: back layer, character, front layer."""
    look = LOOKS.get(prop, 0.0) * (-1.0 if mirrored else 1.0)
    pose = Pose(0.0, 1.0 + breath(t), "open", look=look)
    asleep = prop == "nightcap"
    palette = renderer.skin.palette.body
    mitt = QColor(palette.r, palette.g, palette.b) if body_mitts else None
    for layer in ("back", "front"):
        if layer == "front":
            face = FACES[Expression.NEUTRAL]
            renderer.draw(painter, width, height, pose, face, closure=1.0 if asleep else 0.0)
        draw_prop(
            painter,
            prop,
            body=renderer._body(width, height, pose),
            width=width,
            height=height,
            progress=progress,
            t=t,
            mirrored=mirrored,
            look=look,
            layer=layer,
            mitt=mitt,
        )


def render_sheet(
    props: list[str],
    skins: list[str],
    *,
    background: QColor,
    scale: int = 2,
    height: int = 120,
    seconds: float = 14.0,
    mirrored: bool = False,
    body_mitts: bool = False,
) -> QImage:
    width = round(height * WIDTH_RATIO)
    cell_w, cell_h = width + GAP, height + GAP
    columns = len(PROGRESS) * len(skins)
    sheet_w, sheet_h = LABEL_W + cell_w * columns, HEADER_H * 2 + cell_h * len(props)
    image = QImage(sheet_w * scale, sheet_h * scale, QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(scale)
    image.fill(background)
    ink = QColor(30, 34, 42) if background.lightness() > 128 else QColor(225, 228, 235)
    painter = QPainter(image)
    try:
        font = QFont()
        font.setPixelSize(12)
        painter.setFont(font)
        painter.setPen(ink)
        for k, skin in enumerate(skins):
            x = LABEL_W + k * cell_w * len(PROGRESS)
            title = f"{SKINS[skin].name}, window {width} x {height}, {scale}x"
            painter.drawText(QRectF(x, 0, 400, HEADER_H), Qt.AlignmentFlag.AlignVCenter, title)
            for c, progress in enumerate(PROGRESS):
                box = QRectF(x + c * cell_w, HEADER_H, width, HEADER_H)
                painter.drawText(box, Qt.AlignmentFlag.AlignCenter, f"{progress:.0%}")
        for r, prop in enumerate(props):
            y = HEADER_H * 2 + r * cell_h
            painter.setPen(ink)
            painter.drawText(QRectF(6, y, LABEL_W, cell_h), Qt.AlignmentFlag.AlignVCenter, prop)
            for k, skin in enumerate(skins):
                renderer = CharacterRenderer(SKINS[skin], seed=1)
                for c, progress in enumerate(PROGRESS):
                    painter.save()
                    painter.translate(LABEL_W + (k * len(PROGRESS) + c) * cell_w, y)
                    painter.setPen(QColor(128, 128, 128, 60))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawRect(QRectF(0, 0, width, height))  # the window's edge
                    painter.setClipRect(QRectF(0, 0, width, height))
                    draw_moment(
                        painter,
                        renderer,
                        prop,
                        width=width,
                        height=height,
                        progress=progress,
                        t=progress * seconds,
                        mirrored=mirrored,
                        body_mitts=body_mitts,
                    )
                    painter.restore()
    finally:
        painter.end()
    return image


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("out", type=Path, help="the PNG to write")
    ap.add_argument("--background", choices=tuple(BACKGROUNDS), default="light")
    ap.add_argument("--scale", type=int, default=2, help="device pixels per logical pixel")
    ap.add_argument("--height", type=int, default=120, help="window height in logical px")
    ap.add_argument("--seconds", type=float, default=14.0, help="length of the clip")
    ap.add_argument("--props", default=",".join(sorted(PROP_IDS)))
    ap.add_argument("--skins", default=f"{PREFERRED_SKIN},{DEFAULT_SKIN}")
    ap.add_argument("--mitts", choices=("body", "cream"), default="body")
    ap.add_argument("--mirrored", action="store_true")
    args = ap.parse_args()
    create_qt_app([])
    image = render_sheet(
        args.props.split(","),
        args.skins.split(","),
        background=BACKGROUNDS[args.background],
        scale=args.scale,
        height=args.height,
        seconds=args.seconds,
        mirrored=args.mirrored,
        body_mitts=args.mitts == "body",
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if not image.save(str(args.out)):
        print(f"could not write {args.out}", file=sys.stderr)
        return 1
    print(f"wrote {args.out} ({image.width()} x {image.height()} px)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
