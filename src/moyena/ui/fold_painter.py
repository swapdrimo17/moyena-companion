"""QPainter backend for FOLD (``moyena.character.fold``).

The shapes, colours and paper grain are those of the reference drawing
supplied with the character (``fold.js``), in its own units. What the source
redraws from scratch on every frame is drawn here once: each rigid piece of
paper (head, torso, mitten, shoe, limb, pin, the pages of the book) becomes a
small image, made at twice the resolution of the screen it is shown on, and a
frame only places those images. The eyes, which change shape, and the few
marks beside her are drawn as vectors.

Nothing here knows about time, moods or activities: ``FoldPainter.draw`` takes
a finished ``FoldFrame``.
"""

from __future__ import annotations

import functools
import math
import re
from collections.abc import Callable
from typing import NamedTuple

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
)

from moyena.character.fold.pose import (
    GROUND,
    HIP,
    Effect,
    FoldFrame,
    FoldPose,
    Prop,
    body_y,
    hands_at,
    head_at,
    on_torso,
)
from moyena.character.pose import clamp01, smoothstep

__all__ = ["BODY", "FOOT", "SPAN", "FoldPainter", "rest_frame", "units"]

# The window shows this many reference units from top to bottom, ground at the
# foot. The highest jump and both raised hands fit.
SPAN = 208.0
FOOT = 8.5  # units kept free under the ground: the shadow, her soles when she sits
# Her body at rest, in reference units: left, top, width, height.
BODY = (-52.0, 50.0, 104.0, 156.0)
OVERSAMPLE = 2.0  # pixels of a cached piece for each pixel on the screen

DARK, EDGE, PAPER, SAGE = "#473f3b", "#392f29", "#fae8cd", "#537970"
LIMB, GOLD, INK, SHADOW = "#baa48e", "#cf8241", "#302923", "#4d3225"
EYE_SPREAD = 12.0
EYE_CENTRE = -7.0

_Pt = tuple[float, float]


def units(height: float) -> float:
    """Pixels for one reference unit in a window of ``height``."""
    return height / SPAN


def _colour(text: str, alpha: float = 1.0) -> QColor:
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


class _Pen:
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
            self.p.fillPath(path, _colour(colour, alpha))
            if grain:
                self.p.fillPath(path, self._grain)
        if edge is not None:
            self.p.strokePath(path, _pen(edge, width))

    def path(
        self, text: str, colour: str | None, edge: str | None = EDGE, width: float = 0.72
    ) -> None:
        self.fill(svg(text), colour, edge, width)

    def line(self, text: str, colour: str = INK, width: float = 2.0, alpha: float = 1.0) -> None:
        self.p.strokePath(svg(text), _pen(colour, width, alpha))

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


def _pen(colour: str, width: float, alpha: float = 1.0) -> QPen:
    return QPen(
        _colour(colour, alpha),
        width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )


# -- the pieces of paper ------------------------------------------------------------


def _cast(d: _Pen) -> None:
    """The shadow of her head."""
    d.rect((-46, -24, 99, 60), 10, SHADOW, None, grain=False)


def _head(d: _Pen) -> None:
    d.path(
        "M-42 -27 L37 -31 Q54 -30 54 -19 L52 21 Q51 32 41 32 L-39 32 Q-49 31 -50 20 Z", "#324942"
    )
    d.path(
        "M-48 -23 Q-47 -30 -39 -30 L34 -32 Q47 -32 46 -21 L45 20 Q45 29 35 29 L-39 30 "
        "Q-51 30 -51 20 Z",
        "#514844",
    )
    d.path("M14 -31 L36 -32 Q47 -32 46 -21 L45 20 Q45 29 35 29 L15 29 Z", SAGE, "#30443d")
    d.line("M16 -30 L36 -31 Q45 -30 45 -23", "#91a89b", 1)
    d.path(
        "M-43 -16 Q-42 -23 -35 -23 L19 -24 Q30 -24 30 -15 L29 15 Q29 23 20 23 L-35 24 "
        "Q-44 23 -44 16 Z",
        "#2e2a27",
    )
    d.path(
        "M-43 -17 Q-42 -24 -35 -24 L19 -25 Q30 -25 30 -16 L29 14 Q29 22 20 22 L-35 23 "
        "Q-44 22 -44 15 Z",
        PAPER,
        "#604c3d",
        0.75,
    )
    d.line("M-41 -18 Q-39 -23 -34 -23 L20 -24", "#fff7e7", 1.3)


def _torso(d: _Pen) -> None:
    d.rect((-11, -36, 22, 19), 2, EDGE)
    d.path("M-17 -29 L21 -28 L31 25 L-30 24 Z", EDGE)
    d.path("M-20 -30 L19 -29 L28 23 L-31 22 Z", DARK)
    d.path("M19 -29 L28 23 L-6 22 Z", "#809082")
    d.line("M-29 21 L-20 -28", "#87766a", 0.9)
    d.oval(9, -12, 6.5, 6.5, "#2f211a")
    d.oval(9, -13, 6, 6, GOLD, edge=EDGE, width=0.75, grain=True)
    d.line("M7 -15 L11 -11 M11 -15 L7 -11", "#76462b", 1.35)


def _mitten(d: _Pen) -> None:
    d.path("M-7 -5 Q-6 -9 0 -9 Q6 -9 6 -5 L7 -3 Q11 -6 10 -1 Q10 8 2 9 Q-9 10 -7 -5", DARK)
    d.line("M-6 -4 Q-6 -7 -1 -8", "#94877c", 0.8)


def _shoe(d: _Pen) -> None:
    d.path("M-7 -12 L5 -12 L7 -9 Q18 -8 19 -1 Q20 2 14 2 L-8 2 Z", DARK)
    d.line("M-7 0 H17", "#241e1a", 1)
    d.line("M7 -8 Q14 -7 16 -4", "#857b72", 1)


def _sole(d: _Pen) -> None:
    d.oval(0, 0, 11, 15, DARK, edge=EDGE, width=0.9, grain=True)
    d.oval(0, 0, 8, 12, "#62564e", edge=EDGE, width=0.7, grain=True)


def _pin(d: _Pen) -> None:
    r = 5.6
    d.oval(0.6, 1.1, r + 0.3, r + 0.3, "#443225", alpha=0.36)
    d.oval(0, 0, r, r, "#d0b89d", edge="#775e49", width=0.65, grain=True)
    d.oval(0, 0.35, r * 0.32, r * 0.32, "#8a522a")
    d.oval(-0.3, -0.3, r * 0.29, r * 0.29, "#edc68b")


ROD = 34.0  # length of the cached limb; a frame stretches it a little to fit


def _limb(d: _Pen) -> None:
    w = 10.0
    d.rect((-2, -w / 2 + 1.3, ROD + 4, w), 2, "#785e4e")
    d.rect((-2, -w / 2, ROD + 4, w), 2, LIMB, "#765e4a")
    d.line(f"M0 {-w / 2 + 1} H{ROD}", "#fff3d4", 0.8, 0.45)


def _book(d: _Pen) -> None:
    d.path("M-30 -14 L0 -6 L29 -15 L30 12 L0 22 L-30 13 Z", SAGE)
    d.path(
        "M0 -5 Q-12 -17 -28 -15 L-28 10 Q-11 9 0 19 Q12 9 27 10 L27 -16 Q12 -17 0 -5",
        PAPER,
        "#967550",
    )
    d.line("M0 -5 V18", "#9f7550", 1.5)
    for side in (-1, 1):
        for j in range(3):
            y = j * 4 - 4
            d.line(f"M{side * 6} {y} L{side * 21} {y - 4}", "#bea785", 1)


def _page(d: _Pen) -> None:
    d.path("M0 0 Q9 -16 24 -16 L24 9 Q14 8 0 23 Z", "#fff4dd", "#b2916a")


def _star(d: _Pen) -> None:
    d.path("M0 -9 Q1 0 8 0 Q1 1 0 9 Q-1 1 -8 0 Q-1 -1 0 -9", "#e5a344", "#ab642c", 0.65)


FLAT = 0.118  # how flat the shadow lies


def _ground(d: _Pen) -> None:
    grad = QRadialGradient(0, 0, 68)
    grad.setColorAt(0.0, QColor(75, 48, 20, 66))
    grad.setColorAt(1.0, QColor(75, 48, 20, 0))
    d.p.setPen(Qt.PenStyle.NoPen)
    d.p.setBrush(QBrush(grad))
    d.p.scale(1.0, FLAT)
    d.p.drawEllipse(QPointF(0, 0), 68, 68)


# piece -> (how to draw it, its bounds: left, top, width, height)
_PIECES: dict[str, tuple[Callable[[_Pen], None], tuple[float, float, float, float]]] = {
    "cast": (_cast, (-47, -25, 101, 62)),
    "head": (_head, (-53, -34, 109, 72)),
    "torso": (_torso, (-33, -38, 66, 65)),
    "mitten": (_mitten, (-11, -11, 23, 22)),
    "shoe": (_shoe, (-10, -14, 31, 18)),
    "sole": (_sole, (-13, -17, 26, 34)),
    "pin": (_pin, (-7, -7, 15, 15)),
    "limb": (_limb, (-3, -7, ROD + 6, 15)),
    "book": (_book, (-32, -19, 64, 43)),
    "page": (_page, (-2, -18, 28, 43)),
    "star": (_star, (-10, -11, 20, 22)),
    "ground": (_ground, (-68, -68 * FLAT, 136, 136 * FLAT)),
}


# -- the painter ---------------------------------------------------------------------


class Piece(NamedTuple):
    """A rigid piece of paper: its picture, where that goes, and all of it."""

    pixmap: QPixmap
    target: QRectF
    source: QRectF


class FoldPainter:
    """Draws ``FoldFrame`` values. Keeps the pieces for the sizes it has been
    asked for: one while she stands on one screen."""

    MAX_SIZES = 3

    def __init__(self) -> None:
        self._sizes: dict[int, dict[str, Piece]] = {}

    def pieces(self, pixels_per_unit: float) -> dict[str, Piece]:
        """Every piece at ``pixels_per_unit`` device pixels, made on first use."""
        key = max(1, math.ceil(pixels_per_unit * OVERSAMPLE * 8))
        found = self._sizes.get(key)
        if found is None:
            if len(self._sizes) >= self.MAX_SIZES:
                self._sizes.pop(next(iter(self._sizes)))
            found = {name: self._piece(name, key / 8.0) for name in _PIECES}
            self._sizes[key] = found
        return found

    @staticmethod
    def _piece(name: str, scale: float) -> Piece:
        draw, (x, y, w, h) = _PIECES[name]
        image = QImage(
            math.ceil(w * scale), math.ceil(h * scale), QImage.Format.Format_ARGB32_Premultiplied
        )
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform, True
        )
        painter.scale(image.width() / w, image.height() / h)
        painter.translate(-x, -y)
        draw(_Pen(painter))
        painter.end()
        pixmap = QPixmap.fromImage(image)
        return Piece(pixmap, QRectF(x, y, w, h), QRectF(pixmap.rect()))

    def draw(self, painter: QPainter, width: float, height: float, frame: FoldFrame) -> None:
        painter.save()
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform, True
        )
        k = units(height)
        device = painter.device()
        dpr = device.devicePixelRatioF() if device is not None else 1.0
        zoom = math.hypot(painter.worldTransform().m11(), painter.worldTransform().m12())
        painter.translate(width / 2.0, height - FOOT * k - GROUND * k)
        painter.scale(k, k)
        pieces, opacity = self.pieces(k * dpr * max(zoom, 0.01)), painter.opacity()
        if frame.under is not None and frame.shown < 1.0:
            painter.setOpacity(opacity * (1.0 - frame.shown))
            _Drawing(painter, pieces, frame.under).run()
            painter.setOpacity(opacity * frame.shown)
        _Drawing(painter, pieces, frame).run()
        painter.restore()


_CLIP = Qt.ClipOperation.IntersectClip


class _Drawing:
    """One frame, from the ground up."""

    def __init__(self, painter: QPainter, pieces: dict[str, Piece], frame: FoldFrame) -> None:
        self.p = painter
        self.pieces = pieces
        self.f = frame
        self.pose = frame.pose
        self.base = painter.worldTransform()

    def run(self) -> None:
        pose, frame = self.pose, self.f
        self._ground_shadow()
        self._leg(-1)
        self._leg(1)
        self._put("torso", pose.x, HIP + body_y(pose), pose.torso, self._breath())
        if not frame.arms_front:
            self._arms()
        self._head()
        if frame.arms_front:
            self._arms()
        if frame.prop is not None:
            self._prop(frame.prop)
        self._mittens()
        for effect in frame.effects:
            self._effect(effect)

    # -- placing pieces ---------------------------------------------------------

    def _put(
        self, name: str, x: float, y: float, angle: float = 0.0, size: _Pt = (1.0, 1.0)
    ) -> None:
        """Scaled by ``size``, then turned, then moved to ``x``, ``y``."""
        a, (sx, sy) = math.radians(angle), size
        c, s = math.cos(a), math.sin(a)
        self.p.setWorldTransform(QTransform(sx * c, sx * s, -sy * s, sy * c, x, y) * self.base)
        pixmap, target, source = self.pieces[name]
        self.p.drawPixmap(target, pixmap, source)
        self.p.setWorldTransform(self.base)

    def _rod(self, a: _Pt, b: _Pt, width: float) -> None:
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        self._put(
            "limb", *a, math.degrees(math.atan2(dy, dx)), (max(length, 1.0) / ROD, width / 10.0)
        )

    def _pin(self, at: _Pt, r: float = 5.6) -> None:
        self._put("pin", *at, 0.0, (r / 5.6, r / 5.6))

    # -- the body ---------------------------------------------------------------

    def _breath(self) -> tuple[float, float]:
        c = self.pose.chest
        return 1.0 + 0.014 * c, 1.0 + 0.010 * c

    def _ground_shadow(self) -> None:
        near = max(0.0, 1.0 - self.pose.lift / 90.0)
        opacity = self.p.opacity()
        self.p.setOpacity(opacity * near * self.f.shadow)
        self._put("ground", self.pose.x * 0.8, GROUND, 0.0, (near, near))
        self.p.setOpacity(opacity)

    def _leg(self, side: int) -> None:
        pose, sit = self.pose, smoothstep(self.pose.sit)
        hip = on_torso(pose, side * 14.0, 155.0)
        fx, fy, angle = (
            (pose.lfx, pose.lfy, pose.lfa) if side < 0 else (pose.rfx, pose.rfy, pose.rfa)
        )
        foot = (fx, GROUND - 1.0 - fy - pose.lift)
        ankle = (foot[0], foot[1] - 8.0)
        # The knee gives as the hip comes down towards the foot.
        bend = 1.0 + min(11.0, max(0.0, 42.0 - (foot[1] - 9.0 - hip[1])) * 0.65)
        knee = ((foot[0] + hip[0]) / 2.0 + side * bend, (foot[1] - 9.0 + hip[1]) / 2.0)
        if sit > 0.0:
            seat = GROUND - 17.0 - pose.lift
            knee = _between(knee, (pose.x + side * 34.0, seat), sit)
            ankle = _between(ankle, (pose.x + side * 20.0, seat + 11.0), sit)
            foot = _between(foot, (pose.x + side * 27.0, seat + 6.0), sit)
        self._rod(hip, knee, 12.0 + 3.0 * sit)
        self._rod(knee, ankle, 11.0 + 3.0 * sit)
        self._pin(knee, 5.6 + 0.4 * sit)
        # Sitting down turns the feet towards us: the side view narrows, then
        # the soles open.
        if sit < 0.5:
            self._put("shoe", *foot, angle * (1.0 - sit), (side * (1.0 - 0.9 * sit), 1.0))
        else:
            self._put("sole", *foot, side * 27.0, (0.55 + 0.9 * (sit - 0.5), 1.0))

    def _arms(self) -> None:
        for side, hand in zip((-1, 1), hands_at(self.pose), strict=True):
            shoulder = on_torso(self.pose, side * 19.0, 119.0)
            x, y = hand
            # Hanging arms bend outwards; a raised or reaching arm straightens.
            out = 5.0 + 8.0 * smoothstep((39.0 - abs(x - shoulder[0])) / 16.0)
            drop = 1.0 + 12.0 * smoothstep((24.0 - (y - shoulder[1])) / 16.0)
            elbow = ((shoulder[0] + x) / 2.0 + side * out, (shoulder[1] + y) / 2.0 + drop)
            self._rod(shoulder, elbow, 9.0)
            self._rod(elbow, hand, 9.0)
            self._pin(elbow)

    def _mittens(self) -> None:
        dy = body_y(self.pose)
        for side, (x, y) in zip((-1, 1), hands_at(self.pose), strict=True):
            # Fingers hang down below the shoulder and point up above it.
            raised = smoothstep((128.0 + dy - y) / 18.0)
            self._put("mitten", x, y, side * 180.0 * raised, (-side, 1.0))

    # -- the head ----------------------------------------------------------------

    def _cast_shadow(self, x: float, y: float) -> None:
        """The head's shadow falls on her shoulders. Beside them there is no
        paper to fall on, only somebody's desktop: a trace of it is enough."""
        opacity = self.p.opacity()
        self.p.setOpacity(opacity * 0.06)
        self._put("cast", x, y, self.pose.head)
        self.p.save()
        self.p.setWorldTransform(
            QTransform().rotate(self.pose.torso)
            * QTransform(1, 0, 0, 1, self.pose.x, HIP + body_y(self.pose))
            * self.base
        )
        self.p.setClipPath(svg("M-20 -30 L19 -29 L31 25 L-30 24 Z"), _CLIP)
        self.p.setOpacity(opacity * 0.18)
        self._put("cast", x, y, self.pose.head)
        self.p.restore()
        self.p.setOpacity(opacity)

    def _head(self) -> None:
        pose, frame = self.pose, self.f
        x, y = head_at(pose)
        self._cast_shadow(x, y)
        self._put("head", x, y, pose.head)
        self.p.setWorldTransform(
            QTransform().rotate(pose.head) * QTransform(1, 0, 0, 1, x, y) * self.base
        )
        d = _Pen(self.p)
        look = max(-9.0, min(9.0, pose.look))
        look_y = max(-7.0, min(7.0, pose.look_y))
        for side in (-1, 1):
            self.p.save()
            self.p.translate(EYE_CENTRE + side * EYE_SPREAD + look, look_y)
            self.p.scale(frame.eye_scale, frame.eye_scale)
            _eye(d, frame.eyes, side, clamp01(frame.lids))
            if frame.blush > 0.01:
                d.line(
                    "M-3 10 L-5 13 M2 10 L0 13 M7 10 L5 13", "#c77d63", 1.5, min(frame.blush, 1.0)
                )
            self.p.restore()
        self.p.setWorldTransform(self.base)

    # -- what she holds, and the marks beside her ------------------------------------

    def _prop(self, prop: Prop) -> None:
        if prop.kind != "book" or prop.amount <= 0.01:
            return
        pose = self.pose
        x, y = pose.x + prop.dx, 154.0 + body_y(pose) + prop.dy
        # The book opens from its spine.
        width = smoothstep(prop.amount)
        self._put("book", x, y, prop.angle, (max(width, 0.04), 0.82 + 0.18 * width))
        if 0.0 < prop.turn < 1.0:
            a = math.radians(prop.angle)
            fold = math.cos(math.pi * prop.turn)
            fold = math.copysign(max(abs(fold), 0.03), fold) * width
            lifted = 3.0 * math.sin(math.pi * prop.turn)  # the free edge rises off the book
            self._put(
                "page",
                x + 5.0 * math.sin(a),
                y - 5.0 * math.cos(a) - lifted * 0.4,
                prop.angle - 6.0 * math.sin(math.pi * prop.turn),
                (fold, 1.0),
            )

    def _effect(self, e: Effect) -> None:
        if e.amount <= (0.12 if e.kind == "sparks" else 0.01):
            return
        p = self.p
        if e.kind == "sparks":
            self._put("star", e.x, e.y, e.angle, (e.amount, e.amount))
        elif e.kind == "rays":
            p.save()
            p.translate(e.x, e.y)
            p.rotate(e.angle)
            reach = 0.6 + 0.4 * min(e.amount, 1.0)
            p.scale(reach, reach)
            pen, rays = _Pen(p), "M0 -4 L2 -12 M6 0 L14 -5 M6 6 L12 7"
            pen.line(rays, PAPER, 4.1, 0.5 * e.amount)  # paper round it, for grey desktops
            pen.line(rays, GOLD, 2.7, e.amount)
            p.restore()
        elif e.kind == "zz":
            p.save()
            p.translate(e.x, e.y)
            p.rotate(e.angle)
            size = 0.8 + 0.6 * e.phase
            p.scale(size, size)
            pen, letter = _Pen(p), "M-3.4 -4 H3 L-3.2 4 H3.6"
            pen.line(letter, PAPER, 4.2, e.amount)
            pen.line(letter, SAGE, 2.1, e.amount)
            p.restore()


def _between(a: _Pt, b: _Pt, w: float) -> _Pt:
    return a[0] + (b[0] - a[0]) * w, a[1] + (b[1] - a[1]) * w


def _eye(d: _Pen, kind: str, side: int, lids: float) -> None:
    """One eye. Every shape flattens into the same short line as the lids
    close, so a change of expression can hide in a blink."""
    up = 1.0 - lids
    if lids > 0.97 or kind == "tired" or (kind == "wink" and side > 0):
        d.line("M-5 1 L5 1", INK, 2.6)
    elif kind == "joy":
        _arc(d, 6.0, 1.0 + up, 1.0 - 8.0 * up, 3.2 - 0.6 * lids)
    elif kind == "closed":
        _arc(d, 6.0, 1.0 - up, 1.0 + 6.0 * up, 2.7)
    elif kind == "wow":
        d.oval(0, 0.6 * lids, 3.8 + 1.4 * lids, max(7.0 * up, 1.3), INK)
    elif kind == "star":
        d.p.save()
        d.p.scale(1.0, max(up, 0.16))
        d.fill(svg("M0 -8 L2 -2 L7 0 L2 2 L0 8 L-2 2 L-7 0 L-2 -2 Z"), INK, None, grain=False)
        d.p.restore()
    elif kind == "effort":
        _stroke(d, [(side * 5, -4 * up), (-side * 2, 0), (side * 5, 4 * up)], 3.0)
    elif kind == "doubt":
        y = (2.0 if side < 0 else -3.0) * up
        _stroke(d, [(-4, y), (4, y)], 3.0)
        if side > 0:
            _stroke(d, [(-5, -9), (4, -12)], 1.7)
    elif kind == "sad":
        _stroke(d, [(-4, 1), (4, 1 + (side * 5) * up)], 3.0)
        _stroke(d, [(-4, -6), (4, -6 + side * 4)], 1.7)
    else:  # open and focus; the lids turn the upright eye into the closed line
        focus = kind == "focus"
        tall = 7.0 if focus else 11.0
        h = tall * up + 2.4 * lids
        w = (4.3 if focus else 3.9) + 6.0 * lids * lids
        path = QPainterPath()
        path.addRoundedRect(QRectF(-w / 2.0, -h / 2.0 + lids, w, h), 2.0, min(2.0, h / 2.0))
        d.fill(path, INK, None, grain=False)
        if focus:
            y = -9 + side * 2
            _stroke(d, [(-5, y), (5, y - side * 4)], 1.65)


def _arc(d: _Pen, half: float, ends: float, middle: float, width: float) -> None:
    path = QPainterPath(QPointF(-half, ends))
    path.quadTo(0.0, middle, half, ends)
    d.p.strokePath(path, _pen(INK, width))


def _stroke(d: _Pen, points: list[_Pt], width: float) -> None:
    path = QPainterPath(QPointF(*points[0]))
    for point in points[1:]:
        path.lineTo(QPointF(*point))
    d.p.strokePath(path, _pen(INK, width))


def rest_frame() -> FoldFrame:
    return FoldFrame(FoldPose())
