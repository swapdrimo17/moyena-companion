"""What FOLD is cut from: her colours, the paper grain of the reference and the
few drawing verbs every piece is made with."""

from __future__ import annotations

import functools
import re

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from moyena.character.pose import clamp01

DARK, EDGE, PAPER, SAGE = "#473f3b", "#392f29", "#fae8cd", "#537970"
LIMB, GOLD, INK, SHADOW = "#baa48e", "#cf8241", "#302923", "#4d3225"


def colour_of(text: str, alpha: float = 1.0) -> QColor:
    c = QColor(text)
    c.setAlphaF(clamp01(alpha))
    return c


_TOKEN = re.compile(r"[MLQCHVZ]|-?\d*\.?\d+")
_ARITY = {"M": 2, "L": 2, "Q": 4, "C": 6, "H": 1, "V": 1}


@functools.lru_cache(maxsize=256)
def svg(text: str) -> QPainterPath:
    """The absolute SVG path commands the reference uses, as a Qt path."""
    path, tokens, i, cmd = QPainterPath(), _TOKEN.findall(text), 0, ""
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd, i = tokens[i], i + 1
            if cmd == "Z":
                path.closeSubpath()
                continue
        n = _ARITY[cmd]
        v = [float(token) for token in tokens[i : i + n]]
        i += n
        if cmd == "M":
            path.moveTo(*v)
        elif cmd == "L":
            path.lineTo(*v)
        elif cmd == "H":
            path.lineTo(v[0], path.currentPosition().y())
        elif cmd == "V":
            path.lineTo(path.currentPosition().x(), v[0])
        elif cmd == "Q":
            path.quadTo(*v)
        else:
            path.cubicTo(*v)
    return path


@functools.lru_cache(maxsize=1)
def paper_grain() -> QImage:
    """The reference's 256 x 256 paper grain, number for number."""
    seed = 1234

    def rand() -> float:
        nonlocal seed
        seed = (1664525 * seed + 1013904223) & 0xFFFFFFFF
        return seed / 4294967296.0

    pixels = bytearray(256 * 256 * 4)
    for i in range(0, len(pixels), 4):
        w = rand()
        pixels[i : i + 3] = b"\xff\xff\xff" if w > 0.5 else b"\0\0\0"
        pixels[i + 3] = int(abs(w - 0.5) * 60)
    raw = QImage(bytes(pixels), 256, 256, QImage.Format.Format_RGBA8888)
    image = raw.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    light, dark = QPen(QColor(255, 255, 255, 34), 0.65), QPen(QColor(60, 37, 25, 25), 0.65)
    for _ in range(2500):
        x, y = rand() * 256, rand() * 256
        to = QPointF(x + rand() * 8 - 4, y + rand() * 7 - 3)
        painter.setPen(light if rand() < 0.5 else dark)
        painter.drawLine(QPointF(x, y), to)
    painter.end()
    return image


class PaperPen:
    """The reference's few drawing verbs on a QPainter."""

    def __init__(self, painter: QPainter) -> None:
        self.p = painter
        grain = QBrush(paper_grain())
        grain.setTransform(QTransform().scale(0.48, 0.48))
        self._grain = grain

    def fill(
        self,
        path: QPainterPath,
        colour: str | None,
        edge: str | None = EDGE,
        width: float = 0.72,
        *,
        grain: bool = True,
        alpha: float = 1.0,
    ) -> None:
        if colour is not None:
            self.p.fillPath(path, colour_of(colour, alpha))
            if grain:
                self.p.fillPath(path, self._grain)
        if edge is not None:
            self.p.strokePath(path, ink(edge, width))

    def path(
        self, text: str, colour: str | None, edge: str | None = EDGE, width: float = 0.72
    ) -> None:
        self.fill(svg(text), colour, edge, width)

    def line(self, text: str, colour: str = INK, width: float = 2.0, alpha: float = 1.0) -> None:
        self.p.strokePath(svg(text), ink(colour, width, alpha))

    def oval(
        self,
        x: float,
        y: float,
        a: float,
        b: float,
        colour: str,
        *,
        edge: str | None = None,
        width: float = 0.7,
        grain: bool = False,
        alpha: float = 1.0,
    ) -> None:
        path = QPainterPath()
        path.addEllipse(QPointF(x, y), a, b)
        self.fill(path, colour, edge, width, grain=grain, alpha=alpha)

    def rect(
        self,
        box: tuple[float, float, float, float],
        r: float,
        colour: str,
        edge: str | None = EDGE,
        *,
        grain: bool = True,
    ) -> None:
        path = QPainterPath()
        path.addRoundedRect(QRectF(*box), r, r)
        self.fill(path, colour, edge, grain=grain)


def ink(colour: str, width: float, alpha: float = 1.0) -> QPen:
    return QPen(
        colour_of(colour, alpha),
        width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
