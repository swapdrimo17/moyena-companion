"""QPainter backend for ``moyena.appearance``: draws a skin's body and a face.

Everything that does not change from frame to frame is built once per skin
in *unit body space* (centre at the origin, size 1 x 1) and kept in a
``SkinArt``: the silhouette, gradients, the procedural texture and the gloss.
A frame then only sets a transform (body centre, size, roll) and fills the
cached paths. The face is drawn upright in window coordinates on top.

The texture, the gloss and (for the classic skin) the shading turn with
``Pose.roll``; the silhouette, the base shading of the other skins and the
face stay upright, so the face is always readable while the ball rolls.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QTransform,
)

from moyena.appearance.schema import BodyShape, Colour, Face, Skin

__all__ = ["FACE_FOLLOW", "LOOK_TRAVEL", "SkinArt", "draw_face", "draw_mark"]

LOOK_TRAVEL = 1.1  # how far the eyes move at full gaze, in eye radii
FACE_FOLLOW = 0.035  # how far the whole face shifts towards the gaze, of the body width
_EYE_SHAPE = {"oval": (0.8, 1.1), "round": (0.95, 1.02), "tall": (0.74, 1.18)}
_EYE_SAMPLES = 10
_MOUTH_SAMPLES = 12
_TEXTURE_RADIUS = 0.36  # texture marks stay this far inside the body (unit radius 0.5)


def qcolour(c: Colour, alpha_scale: float = 1.0) -> QColor:
    return QColor(c.r, c.g, c.b, max(0, min(255, round(c.a * alpha_scale))))


def _clamp(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return min(max(x, lo), hi)


# -- unit-space silhouettes -----------------------------------------------------------


def body_path(shape: BodyShape) -> QPainterPath:
    """The silhouette in unit body space: inside the square (-0.5, -0.5)-(0.5, 0.5)."""
    path = QPainterPath()
    unit = QRectF(-0.5, -0.5, 1.0, 1.0)
    if shape.kind == "pebble":
        path.addRoundedRect(unit, shape.corner_x, shape.corner_y)
    elif shape.kind == "bubble":
        path.addEllipse(unit)
    elif shape.kind == "mochi":
        n = 96
        for i in range(n):
            a = 2.0 * math.pi * i / n
            s = math.sin(a)
            # A flatter, slightly wider base: the lower half is pushed out
            # towards the ground line, like a soft mochi settling.
            y = 0.5 * s if s < 0 else 0.5 * s ** (1.0 - shape.bottom_flatten)
            x = 0.5 * math.cos(a) * (0.97 + 0.03 * max(s, 0.0))
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)
        path.closeSubpath()
    else:  # puff: soft scallops around an ellipse
        n = shape.bumps
        inner = 0.5 / (1.0 + shape.bump_depth)
        outer = inner * (1.0 + 2.6 * shape.bump_depth)
        start = -math.pi / 2.0
        path.moveTo(inner * math.cos(start), inner * math.sin(start))
        for k in range(n):
            a0 = start + 2.0 * math.pi * k / n
            a1 = start + 2.0 * math.pi * (k + 1) / n
            mid = (a0 + a1) / 2.0
            path.quadTo(
                outer * math.cos(mid),
                outer * math.sin(mid),
                inner * math.cos(a1),
                inner * math.sin(a1),
            )
        path.closeSubpath()
    return path


def _star(path: QPainterPath, x: float, y: float, size: float, waist: float = 0.28) -> None:
    """A four-point star (a sparkle) centred at (x, y)."""
    pts = []
    for i in range(8):
        a = math.pi / 4.0 * i - math.pi / 2.0
        r = size if i % 2 == 0 else size * waist
        pts.append(QPointF(x + r * math.cos(a), y + r * math.sin(a)))
    path.moveTo(pts[0])
    for p in pts[1:]:
        path.lineTo(p)
    path.closeSubpath()


def _scatter(rng: random.Random, n: int, radius: float) -> list[tuple[float, float, float]]:
    """``n`` points spread evenly over a disc (with jitter) and a size factor each."""
    out = []
    golden = math.pi * (3.0 - math.sqrt(5.0))
    for i in range(n):
        r = radius * math.sqrt((i + 0.5) / n) * rng.uniform(0.85, 1.0)
        a = i * golden + rng.uniform(-0.3, 0.3)
        out.append((r * math.cos(a), r * math.sin(a), rng.uniform(0.6, 1.4)))
    return out


class SkinArt:
    """Qt objects for one skin, built once and reused for every frame."""

    def __init__(self, skin: Skin) -> None:
        self.skin = skin
        pal, light, tex = skin.palette, skin.lighting, skin.texture
        self.colours = {
            name: qcolour(getattr(pal, name))
            for name in (
                "body",
                "body_light",
                "body_dark",
                "outline",
                "eye",
                "eye_shine",
                "mouth",
                "tongue",
                "cheek",
                "ink",
                "sparkle",
                "sweat",
                "anger",
                "highlight",
            )
        }
        self.shadow = qcolour(pal.shadow, light.ground_shadow)
        self.path = body_path(skin.shape)

        grad = QRadialGradient(light.light_x, light.light_y, light.light_radius)
        grad.setColorAt(0.0, self.colours["body_light"])
        grad.setColorAt(light.light_stop, self.colours["body"])
        grad.setColorAt(1.0, self.colours["body_dark"])
        self.base = QBrush(grad)

        # Pearlescent film: soft blobs of the sheen colours spaced around the
        # body. They turn with the roll, like oil on a soap bubble.
        self.sheen: list[QBrush] = []
        for i, c in enumerate(tex.sheen if tex.sheen_opacity > 0 else ()):
            a = 2.0 * math.pi * i / len(tex.sheen) - math.pi / 2.0
            blob = QRadialGradient(0.3 * math.cos(a), 0.3 * math.sin(a), 0.5)
            blob.setColorAt(0.0, qcolour(c))
            blob.setColorAt(1.0, qcolour(c, 0.0))
            self.sheen.append(QBrush(blob))

        self.core: QBrush | None = None
        if light.core_shadow > 0:
            lin = QLinearGradient(0.0, 0.0, 0.0, 0.5)
            lin.setColorAt(0.0, qcolour(pal.body_dark, 0.0))
            lin.setColorAt(1.0, qcolour(pal.body_dark, light.core_shadow))
            self.core = QBrush(lin)

        # Rim light: an off-centre ring that only reaches the lower edge (light
        # passing through a translucent body).
        self.rim: QBrush | None = None
        if light.rim > 0:
            ring = QRadialGradient(0.0, -0.14, 0.66)
            hl = pal.highlight
            ring.setColorAt(0.0, qcolour(hl, 0.0))
            ring.setColorAt(0.8, qcolour(hl, 0.0))
            ring.setColorAt(0.94, qcolour(hl, light.rim * 0.75))
            ring.setColorAt(1.0, qcolour(hl, 0.0))
            self.rim = QBrush(ring)

        self.texture, self.texture_brush, self.texture2, self.texture2_brush = self._texture()

        self.gloss: QPainterPath | None = None
        self.gloss_brush: QBrush | None = None
        if light.specular > 0 and light.specular_size > 0:
            s = light.specular_size
            gloss = QPainterPath()
            gloss.addEllipse(QPointF(0.0, 0.0), s * 0.5, s * 0.26)
            gloss = QTransform().translate(-0.17, -0.3).rotate(-28.0).map(gloss)
            gloss.addEllipse(QPointF(0.05, -0.38), s * 0.1, s * 0.1)
            self.gloss = gloss
            self.gloss_brush = QBrush(qcolour(pal.highlight, light.specular))

        self.turning = bool(self.sheen or self.texture or self.gloss) or tex.kind == "fluff"
        self.static = self.core is not None or self.rim is not None
        self._images: dict[int, tuple[QImage | None, QImage | None]] = {}

    def _texture(
        self,
    ) -> tuple[QPainterPath | None, QBrush | None, QPainterPath | None, QBrush | None]:
        tex, pal = self.skin.texture, self.skin.palette
        if tex.kind == "smooth":
            return None, None, None, None
        rng = random.Random(tex.seed)
        main, extra = QPainterPath(), QPainterPath()
        size = tex.mark_size * 0.5  # mark_size is a fraction of the radius
        if tex.kind == "gloss":  # tiny bubbles suspended in jelly
            for x, y, k in _scatter(rng, tex.density, _TEXTURE_RADIUS):
                main.addEllipse(QPointF(x, y), size * k, size * k)
            return main, QBrush(qcolour(pal.highlight, tex.opacity)), None, None
        if tex.kind == "fluff":  # drawn into an image: see _paint_fluff
            return None, None, None, None
        # stars: a few four-point stars and pin-prick dots inside the bubble
        for x, y, k in _scatter(rng, tex.density, _TEXTURE_RADIUS):
            _star(main, x, y, size * k)
        for x, y, k in _scatter(rng, tex.density * 2, _TEXTURE_RADIUS + 0.04):
            extra.addEllipse(QPointF(x, y), size * 0.12 * k, size * 0.12 * k)
        brush = QBrush(qcolour(pal.highlight, tex.opacity))
        return main, brush, extra, QBrush(qcolour(pal.highlight, tex.opacity * 0.7))

    def _paint_fluff(self, painter: QPainter) -> None:
        """Soft, out-of-focus light tufts and a few soft shaded dips."""
        tex, pal = self.skin.texture, self.skin.palette
        rng = random.Random(tex.seed)
        radius = tex.mark_size * 0.5
        for x, y, k in _scatter(rng, tex.density, _TEXTURE_RADIUS):
            r = radius * k * 1.5
            tuft = QRadialGradient(x, y, r)
            tuft.setColorAt(0.0, qcolour(pal.body_light, tex.opacity))
            tuft.setColorAt(0.55, qcolour(pal.body_light, tex.opacity * 0.6))
            tuft.setColorAt(1.0, qcolour(pal.body_light, 0.0))
            painter.setBrush(QBrush(tuft))
            painter.drawEllipse(QPointF(x, y), r, r)
        for x, y, k in _scatter(rng, tex.density // 3, _TEXTURE_RADIUS - 0.04):
            r = radius * k * 1.1
            dent = QRadialGradient(x, y, r)
            dent.setColorAt(0.0, qcolour(pal.body_dark, tex.opacity * 0.35))
            dent.setColorAt(1.0, qcolour(pal.body_dark, 0.0))
            painter.setBrush(QBrush(dent))
            painter.drawEllipse(QPointF(x, y), r, r)

    def _layer_image(self, size: int, turning: bool) -> QImage:
        """Render the turning layers (sheen, texture, gloss) or the static ones
        (core shadow, rim light) once, in unit body space, masked by the
        silhouette. Frames then draw one image instead of many fills."""
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.scale(size, size)
            painter.translate(0.5, 0.5)
            painter.setPen(Qt.PenStyle.NoPen)
            if turning:
                painter.setOpacity(self.skin.texture.sheen_opacity)
                for blob in self.sheen:
                    painter.setBrush(blob)
                    painter.drawPath(self.path)
                painter.setOpacity(1.0)
                if self.skin.texture.kind == "fluff":
                    self._paint_fluff(painter)
                for shape, brush in (
                    (self.texture, self.texture_brush),
                    (self.texture2, self.texture2_brush),
                    (self.gloss, self.gloss_brush),
                ):
                    if shape is not None and brush is not None:
                        painter.setBrush(brush)
                        painter.drawPath(shape)
            else:
                for layer in (self.core, self.rim):
                    if layer is not None:
                        painter.setBrush(layer)
                        painter.drawPath(self.path)
            # Keep only what is inside the silhouette.
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.setBrush(QColor(0, 0, 0, 255))
            painter.drawPath(self.path)
        finally:
            painter.end()
        return image

    def layer_images(self, pixels: float) -> tuple[QImage | None, QImage | None]:
        """(turning, static) layer images for a body about ``pixels`` device
        pixels wide, cached per 32 px size bucket."""
        bucket = max(64, math.ceil(pixels * 1.25 / 32.0) * 32)
        images = self._images.get(bucket)
        if images is None:
            images = (
                self._layer_image(bucket, True) if self.turning else None,
                self._layer_image(bucket, False) if self.static else None,
            )
            self._images[bucket] = images
        return images

    # -- drawing --------------------------------------------------------------------

    def draw_shadow(self, painter: QPainter, rect: QRectF) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.shadow)
        painter.drawEllipse(rect)

    def draw_body(self, painter: QPainter, body: QRectF, roll: float, height: float) -> None:
        """Fill and outline the body in ``body`` (window coordinates), with the
        texture, sheen and gloss turned by ``roll`` radians.

        A skin without extra layers (classic) is one drawPath, as before Phase
        5A; the others add one or two cached images."""
        light = self.skin.lighting
        degrees = math.degrees(roll)
        centre = body.center()
        to_body = QTransform().translate(centre.x(), centre.y()).scale(body.width(), body.height())
        path = self.path
        if roll and self.skin.shape.kind == "puff":
            # A round puff shows its roll in its scalloped edge as well; other
            # silhouettes (a flat-bottomed mochi) stay upright.
            path = QTransform().rotate(degrees).map(self.path)
        outline = to_body.map(path)
        base = QBrush(self.base)
        if roll and light.shading_follows_roll:
            base.setTransform(QTransform().rotate(degrees) * to_body)
        else:
            base.setTransform(to_body)
        pen: QPen | None = None
        if light.outline_width > 0:
            pen = QPen(self.colours["outline"], max(1.5, height / 60.0) * light.outline_width)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        layered = self.turning or self.static
        painter.setPen(pen if pen is not None and not layered else Qt.PenStyle.NoPen)
        painter.setBrush(base)
        painter.drawPath(outline)
        if not layered:
            return
        dpr = painter.device().devicePixelRatioF() if painter.device() is not None else 1.0
        turning, static = self.layer_images(body.width() * dpr)
        unit = QRectF(-0.5, -0.5, 1.0, 1.0)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setTransform(to_body, True)
        if static is not None:
            painter.drawImage(unit, static)
        if turning is not None:
            painter.rotate(degrees)
            painter.drawImage(unit, turning)
        painter.restore()
        if pen is not None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(pen)
            painter.drawPath(outline)


# -- the face -------------------------------------------------------------------------


@lru_cache(maxsize=256)
def _eye_path(
    side: int, rx: float, ry: float, *, open_: float, curve: float, smile: float, tilt: float
) -> tuple[QPainterPath, float]:
    """Eye outline around (0, 0) and its thickness across the middle half.
    Upper and lower boundaries are sampled, then shaped by the lids: tilt
    (cross or worried), the lower lid of a smile (^ at 1) and closure towards
    ``curve`` (an arch, a line or a bowl). Cached: callers pass sizes in eye
    radii, rounded, so a settled face reuses its paths every frame."""
    inner = -side  # the inner corner is towards the middle of the face
    tops: list[QPointF] = []
    bots: list[QPointF] = []
    thinnest = 2.0 * ry
    for i in range(_EYE_SAMPLES + 1):
        u = -math.cos(math.pi * i / _EYE_SAMPLES)
        h = math.sqrt(max(0.0, 1.0 - u * u))
        top = -ry * h
        bot = ry * h
        bot += (top - bot) * smile  # the lower lid rises into an arch
        if tilt:
            k = 0.5 + 0.5 * u * inner if tilt > 0 else 0.5 - 0.5 * u * inner
            top = max(top, -ry + abs(tilt) * 1.25 * ry * k)
        c = curve * ry * 0.55 * h
        top = c + (top - c) * open_
        bot = c + (bot - c) * open_
        bot = max(bot, top)
        if abs(u) <= 0.5:
            thinnest = min(thinnest, bot - top)
        tops.append(QPointF(u * rx, top))
        bots.append(QPointF(u * rx, bot))
    path = QPainterPath(tops[0])
    for p in tops[1:]:
        path.lineTo(p)
    for p in reversed(bots):
        path.lineTo(p)
    path.closeSubpath()
    return path, thinnest


def _eye(
    painter: QPainter,
    art: SkinArt,
    centre: QPointF,
    *,
    r: float,
    side: int,
    face: Face,
    closure: float,
    pen_w: float,
) -> tuple[float, float]:
    """Draw one eye; returns its half height and how open it is."""
    sx, sy = _EYE_SHAPE[art.skin.face.eye_shape]
    scale = face.eye_scale * (1.0 + side * face.eye_asymmetry * 0.3)
    open_ = face.eye_open * (1.0 - closure)
    curve = face.closed_curve
    wink = max(0.0, side * face.wink)
    if wink:  # a wink closes into a happy arch
        open_ *= 1.0 - wink
        curve += (-1.0 - curve) * wink
    smile = face.eye_smile
    rx = r * sx * scale * (1.0 + 0.25 * smile + 0.22 * (1.0 - open_))
    ry = r * sy * scale * (1.0 - 0.3 * smile)
    painter.setBrush(art.colours["eye"])
    if open_ >= 0.999 and smile <= 0.001 and not face.lid_tilt:
        # A plainly open eye is an ellipse: the cheapest shape to fill.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(centre, rx, ry)
    else:
        # Geometry in eye radii (r = 1), rounded for the cache, then placed.
        shape = {
            "open_": _q(open_),
            "curve": _q(curve),
            "smile": _q(smile),
            "tilt": _q(face.lid_tilt),
        }
        path, thinnest = _eye_path(side, _q(rx / r), _q(ry / r), **shape)
        if thinnest * r > pen_w:  # thick enough to fill without a stroke
            painter.setPen(Qt.PenStyle.NoPen)
        else:
            # Thin (closing, ^, a line): shrink by half a pen and stroke with
            # round caps, so it never vanishes and keeps the same size.
            half = pen_w / 2.0
            rx_n, ry_n = _q(max(rx - half, 0.5) / r), _q(max(ry - half, 0.5) / r)
            path, _ = _eye_path(side, rx_n, ry_n, **shape)
            pen = QPen(art.colours["eye"], pen_w)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
        painter.drawPath(QTransform().translate(centre.x(), centre.y()).scale(r, r).map(path))

    shine = art.skin.face.shine * _clamp((open_ - 0.45) / 0.35, 0.0, 1.0)
    shine *= _clamp(1.0 - smile * 1.6, 0.0, 1.0)
    if shine > 0.02:
        painter.setPen(Qt.PenStyle.NoPen)
        dot = QPointF(centre.x() - r * 0.25 * scale, centre.y() - r * 0.4 * scale)
        if face.lid_tilt:  # keep the highlight below a lowered lid
            dot.setY(dot.y() + abs(face.lid_tilt) * r * 0.45 * scale)
        sparkle = face.sparkle
        size = r * 0.28 * scale * (1.0 - 0.3 * sparkle)
        painter.setOpacity(shine)
        painter.setBrush(art.colours["eye_shine"])
        painter.drawEllipse(dot, size, size)
        if sparkle > 0.02:
            star = QPainterPath()
            _star(
                star, centre.x() + r * 0.22 * scale, centre.y() - r * 0.28 * scale, r * 0.62 * scale
            )
            star.addEllipse(
                QPointF(centre.x() - r * 0.2 * scale, centre.y() + r * 0.42 * scale),
                r * 0.16 * scale,
                r * 0.16 * scale,
            )
            painter.setOpacity(shine * sparkle)
            painter.drawPath(star)
        painter.setOpacity(1.0)
    return r * sy * scale, open_


def _brow(
    painter: QPainter,
    art: SkinArt,
    eye: QPointF,
    *,
    r: float,
    eye_half: float,
    side: int,
    face: Face,
    pen_w: float,
) -> None:
    lift = face.brow_raise * r * 0.75 + side * face.brow_asymmetry * r * 0.5
    y = eye.y() - eye_half - r * 0.7 - lift
    half = r * 0.85
    inner = -side
    tilt = face.brow_tilt * r * 0.5
    a = QPointF(eye.x() - inner * half, y - tilt)  # outer end
    b = QPointF(eye.x() + inner * half, y + tilt)  # inner end
    ctrl = QPointF((a.x() + b.x()) / 2.0, (a.y() + b.y()) / 2.0 - r * 0.3)
    path = QPainterPath(a)
    path.quadTo(ctrl, b)
    pen = QPen(qcolour_alpha(art.colours["eye"], face.brows), pen_w * 0.75)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)


def qcolour_alpha(c: QColor, scale: float) -> QColor:
    out = QColor(c)
    out.setAlpha(max(0, min(255, round(c.alpha() * scale))))
    return out


@lru_cache(maxsize=128)
def _mouth_shape(
    curve: float, open_: float, wave: float, tilt: float
) -> tuple[QPainterPath, QPointF]:
    """Mouth outline for a width of 1 centred at (0, 0) (closed for an open
    mouth, a polyline otherwise) and the point on the lower lip where a
    tongue goes. Cached: a settled face reuses it every frame."""
    k = 0.42
    roundness = open_ * (1.0 - abs(curve))  # an open, uncurved mouth is an O
    uppers: list[QPointF] = []
    lowers: list[QPointF] = []
    n = _MOUTH_SAMPLES * 2 if wave > 0.05 else _MOUTH_SAMPLES
    for i in range(n + 1):
        u = -math.cos(math.pi * i / n) if wave <= 0.05 else -1.0 + 2.0 * i / n
        h = math.sqrt(max(0.0, 1.0 - u * u))
        y = curve * k * (1.0 - u * u) * (1.0 - 0.7 * open_)
        y -= tilt * k * 0.6 * u
        y += wave * 0.09 * math.sin(3.0 * math.pi * u)
        uppers.append(QPointF(u / 2.0, y - roundness * 0.38 * h))
        lowers.append(QPointF(u / 2.0, y + open_ * (0.42 + 0.22 * max(curve, 0.0)) * h))
    path = QPainterPath(uppers[0])
    for p in uppers[1:]:
        path.lineTo(p)
    if open_ > 0.04:
        for p in reversed(lowers):
            path.lineTo(p)
        path.closeSubpath()
    return path, lowers[n * 3 // 5]


def _q(x: float) -> float:
    """Round a shape parameter for the geometry caches (invisible at any size)."""
    return round(x, 3)


def _mouth(
    painter: QPainter, art: SkinArt, centre: QPointF, *, bw: float, face: Face, pen_w: float
) -> None:
    style = art.skin.face
    vis = max(face.mouth_size, style.rest_mouth)
    if vis <= 0.02:
        return
    w = bw * face.mouth_width * (0.55 + 0.45 * vis)
    open_ = _q(face.mouth_open)
    unit, lip = _mouth_shape(_q(face.mouth_curve), open_, _q(face.mouth_wave), _q(face.mouth_tilt))
    place = QTransform().translate(centre.x(), centre.y()).scale(w, w)
    opacity = min(1.0, vis * 2.0)
    painter.setOpacity(opacity)
    pen = QPen(art.colours["eye"], pen_w * 0.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    if open_ > 0.04:
        painter.setBrush(art.colours["mouth"])
    else:
        painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(place.map(unit))
    if face.tongue > 0.02:
        _tongue(painter, art, place.map(lip), w=w, amount=face.tongue, pen_w=pen_w)
        # Redraw the lip over the tongue's root so it comes out of the mouth.
        painter.setOpacity(opacity)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(place.map(unit))
    painter.setOpacity(1.0)


def _tongue(
    painter: QPainter, art: SkinArt, root: QPointF, *, w: float, amount: float, pen_w: float
) -> None:
    """A tongue poking out below the lip at ``root``: a rounded U whose flat
    top hides under the lip line, with a soft centre groove. Only the
    rounded part is outlined, so it reads as coming out of the mouth rather
    than as a separate blob. Part way through a blend (``amount`` < 1) it
    grows and fades in, instead of showing as a flat dark bar under the
    lip."""
    amount = min(amount, 1.0)
    tw = w * 0.46 * (0.75 + 0.25 * amount)
    th = w * 0.40 * (0.55 + 0.45 * amount)
    painter.setOpacity(painter.opacity() * amount)
    left, right = root.x() - tw / 2.0, root.x() + tw / 2.0
    top = root.y() - th * 0.12  # tucked under the lip
    shape = QPainterPath(QPointF(left, top))
    shape.lineTo(left, top + th * 0.45)
    shape.cubicTo(left, top + th * 1.05, right, top + th * 1.05, right, top + th * 0.45)
    shape.lineTo(right, top)
    shape.closeSubpath()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(art.colours["tongue"])
    painter.drawPath(shape)
    outline = QPainterPath(QPointF(left, top + th * 0.1))
    outline.lineTo(left, top + th * 0.45)
    outline.cubicTo(left, top + th * 1.05, right, top + th * 1.05, right, top + th * 0.45)
    outline.lineTo(right, top + th * 0.1)
    edge = QPen(art.colours["eye"], pen_w * 0.5)
    edge.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(edge)
    painter.drawPath(outline)
    groove = QPen(art.colours["eye"], pen_w * 0.3)
    groove.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(groove)
    painter.drawLine(QPointF(root.x(), top + th * 0.2), QPointF(root.x(), top + th * 0.5))


def _cheeks(painter: QPainter, art: SkinArt, body: QRectF, fcx: float, face: Face) -> None:
    style = art.skin.face
    if face.blush <= 0.01 or style.cheek_size <= 0:
        return
    bw, bh = body.width(), body.height()
    cr = bw * style.cheek_size
    cy = body.top() + bh * style.cheek_height
    f = 0.85 + 0.15 * face.blush
    colour = qcolour_alpha(art.colours["cheek"], face.blush)
    painter.setPen(Qt.PenStyle.NoPen)
    for side in (-1, 1):
        c = QPointF(fcx + side * bw * style.cheek_spacing / 2.0, cy)
        if style.cheek_style == "soft":
            grad = QRadialGradient(c, cr * 1.7 * f)
            grad.setColorAt(0.0, colour)
            grad.setColorAt(1.0, qcolour_alpha(colour, 0.0))
            painter.setBrush(QBrush(grad))
            painter.drawEllipse(c, cr * 1.7 * f, cr * 1.2 * f)
        else:
            painter.setBrush(colour)
            painter.drawEllipse(c, cr * 1.3 * f, cr * 0.8 * f)


def draw_face(
    painter: QPainter,
    art: SkinArt,
    body: QRectF,
    face: Face,
    *,
    look: float = 0.0,
    closure: float = 0.0,
    height: float = 120.0,
    width: float | None = None,
) -> None:
    """Draw ``face`` upright on ``body``. ``look`` (the pose's gaze, -1 to 1)
    adds to the face's own gaze and shifts the face a little that way;
    ``closure`` (0-1) is the blink layer, applied over the expression.
    With ``width``, accent marks are kept inside the ``width`` x ``height``
    window."""
    style = art.skin.face
    bw, bh = body.width(), body.height()
    look = _clamp(look)
    fcx = body.center().x() + look * bw * FACE_FOLLOW
    r = bw * style.eye_size
    gaze = _clamp(face.gaze_x * (1.0 - abs(look)) + look)
    gx = gaze * r * LOOK_TRAVEL
    gy = face.gaze_y * r * 0.5
    ey = body.top() + bh * style.eye_height
    pen_w = max(1.8, height / 45.0) * style.line_weight

    _cheeks(painter, art, body, fcx, face)
    eyes = []
    for side in (-1, 1):
        centre = QPointF(fcx + side * bw * style.eye_spacing / 2.0 + gx, ey + gy)
        half, _ = _eye(
            painter, art, centre, r=r, side=side, face=face, closure=closure, pen_w=pen_w
        )
        eyes.append((centre, half, side))
    if face.brows > 0.02:
        for centre, half, side in eyes:
            # Brows follow the eyes' position, not their sideways gaze.
            anchor = QPointF(centre.x() - gx * 0.6, centre.y() - gy)
            _brow(painter, art, anchor, r=r, eye_half=half, side=side, face=face, pen_w=pen_w)
    mouth = QPointF(
        fcx + face.mouth_shift * bw * 0.12 + gx * 0.3, body.top() + bh * style.mouth_height
    )
    _mouth(painter, art, mouth, bw=bw, face=face, pen_w=pen_w)
    if face.mark != "none" and face.mark_strength > 0.02:
        left_eye = eyes[0][0]
        draw_mark(
            painter,
            art,
            face.mark,
            strength=face.mark_strength,
            body=body,
            height=height,
            tear_at=QPointF(left_eye.x(), left_eye.y() + eyes[0][1] + r * 0.6),
            window=None if width is None else QRectF(0.0, 0.0, width, height),
        )


# -- accent marks -------------------------------------------------------------------------


def _ink_pen(colour: QColor, width: float) -> QPen:
    pen = QPen(colour, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _stroke_with_halo(painter: QPainter, path: QPainterPath, colour: QColor, width: float) -> None:
    """Stroke with a pale halo under it, so the mark reads on dark and light
    desktops alike."""
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(_ink_pen(QColor(255, 255, 255, 190), width * 2.2))
    painter.drawPath(path)
    painter.setPen(_ink_pen(colour, width))
    painter.drawPath(path)


def _dot_with_halo(
    painter: QPainter, centre: QPointF, radius: float, colour: QColor, halo: float
) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 190))
    painter.drawEllipse(centre, radius + halo, radius + halo)
    painter.setBrush(colour)
    painter.drawEllipse(centre, radius, radius)


def _drop(x: float, y: float, size: float) -> QPainterPath:
    """A teardrop with its point up, centred on its round part at (x, y)."""
    path = QPainterPath(QPointF(x, y - size * 1.7))
    path.cubicTo(
        x + size * 0.35, y - size * 0.9, x + size, y - size * 0.4, x + size, y + size * 0.1
    )
    path.arcTo(QRectF(x - size, y - size * 0.9, 2 * size, 2 * size), 0.0, -180.0)
    path.cubicTo(x - size, y - size * 0.4, x - size * 0.35, y - size * 0.9, x, y - size * 1.7)
    return path


@dataclass(frozen=True, slots=True)
class _Anchor:
    """Where and how big accent marks are drawn for one frame."""

    body: QRectF
    u: float  # mark size unit
    w: float  # stroke width
    colours: dict[str, QColor]
    tear_at: QPointF | None
    window: QRectF | None = None  # keep marks inside this, when given


_MARK_MARGIN = 1.0  # px kept between a mark and the window edge


def _keep_in(a: _Anchor, x: float, y: float, r: float) -> tuple[float, float]:
    """Move a part of radius ``r`` at (x, y) inside the window's top, left
    and right edges (the body never reaches the bottom)."""
    if a.window is None:
        return x, y
    lo, hi = a.window.left() + _MARK_MARGIN + r, a.window.right() - _MARK_MARGIN - r
    return min(max(x, lo), hi), max(y, a.window.top() + _MARK_MARGIN + r)


def _sparkle(painter: QPainter, a: _Anchor) -> None:
    b, u = a.body, a.u
    pen_w = max(1.0, a.w * 0.45)
    path = QPainterPath()
    for x0, y0, size in (
        (b.right() - b.width() * 0.02, b.top() + b.height() * 0.04, u * 1.35),
        (b.left() + b.width() * 0.04, b.top() + b.height() * 0.14, u * 0.95),
        (b.right() + b.width() * 0.04, b.top() + b.height() * 0.3, u * 0.6),
    ):
        # Each star on its own: they sit on both sides of a wide (crouching) body.
        x, y = _keep_in(a, x0, y0, size + pen_w / 2.0)
        _star(path, x, y, size, 0.3)
    painter.setPen(_ink_pen(QColor(150, 90, 0, 200), pen_w))
    painter.setBrush(a.colours["sparkle"])
    painter.drawPath(path)


def _exclaim(painter: QPainter, a: _Anchor) -> None:
    b, u, w = a.body, a.u, a.w
    x, y = b.right() - b.width() * 0.02, b.top() - b.height() * 0.02
    bar = QPainterPath(QPointF(x, y - u * 1.4))
    bar.lineTo(x - u * 0.12, y + u * 0.45)
    _stroke_with_halo(painter, bar, a.colours["ink"], w * 1.25)
    _dot_with_halo(
        painter, QPointF(x - u * 0.16, y + u * 1.05), w * 0.75, a.colours["ink"], w * 0.6
    )


def _question(painter: QPainter, a: _Anchor) -> None:
    b, w = a.body, a.w
    x, y, s = b.right() - b.width() * 0.02, b.top(), a.u * 0.75
    q = QPainterPath()
    q.moveTo(x - s, y - s * 0.9)
    q.cubicTo(x - s, y - s * 2.3, x + s * 1.2, y - s * 2.2, x + s * 0.9, y - s * 0.9)
    q.cubicTo(x + s * 0.7, y - s * 0.1, x, y - s * 0.2, x, y + s * 0.75)
    _stroke_with_halo(painter, q, a.colours["ink"], w * 1.2)
    _dot_with_halo(painter, QPointF(x, y + s * 1.6), w * 0.7, a.colours["ink"], w * 0.6)


def _dots(painter: QPainter, a: _Anchor) -> None:
    b, u = a.body, a.u
    for i, rad in enumerate((0.26, 0.38, 0.52)):
        centre = QPointF(
            b.right() - b.width() * 0.14 + i * u * 1.05, b.top() + b.height() * 0.03 - i * u * 0.95
        )
        _dot_with_halo(painter, centre, u * rad, a.colours["ink"], a.w * 0.5)


def _zz(painter: QPainter, a: _Anchor) -> None:
    b, u = a.body, a.u
    path = QPainterPath()
    for x, y, s in (
        (b.right() - b.width() * 0.1, b.top() - b.height() * 0.05, u * 0.75),
        (b.right() + b.width() * 0.02, b.top() - b.height() * 0.21, u * 0.5),
    ):
        path.moveTo(x - s, y - s)
        path.lineTo(x + s, y - s)
        path.lineTo(x - s, y + s)
        path.lineTo(x + s, y + s)
    _stroke_with_halo(painter, path, a.colours["ink"], a.w)


def _anger(painter: QPainter, a: _Anchor) -> None:
    b = a.body
    x, y, s = b.right() - b.width() * 0.04, b.top() + b.height() * 0.06, a.u * 0.62
    path = QPainterPath()
    for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        # four bent strokes pointing out of a centre: the "cross vein"
        path.moveTo(x + dx * s * 0.3, y + dy * s * 1.1)
        path.quadTo(x + dx * s * 0.35, y + dy * s * 0.35, x + dx * s * 1.1, y + dy * s * 0.3)
    _stroke_with_halo(painter, path, a.colours["anger"], a.w * 1.1)


def _drop_mark(painter: QPainter, a: _Anchor, centre: QPointF, size: float) -> None:
    path = _drop(centre.x(), centre.y(), size)
    painter.setPen(_ink_pen(QColor(60, 110, 170, 220), max(1.0, a.w * 0.5)))
    painter.setBrush(a.colours["sweat"])
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 220))
    painter.drawEllipse(
        QPointF(centre.x() - size * 0.35, centre.y() - size * 0.1), size * 0.22, size * 0.3
    )


def _sweat(painter: QPainter, a: _Anchor) -> None:
    b = a.body
    _drop_mark(
        painter, a, QPointF(b.right() - b.width() * 0.04, b.top() + b.height() * 0.3), a.u * 0.6
    )


def _tear(painter: QPainter, a: _Anchor) -> None:
    b = a.body
    centre = a.tear_at or QPointF(b.left() + b.width() * 0.3, b.top() + b.height() * 0.62)
    _drop_mark(painter, a, centre, a.u * 0.42)


def _note(painter: QPainter, a: _Anchor) -> None:
    b, w = a.body, a.w
    x, y, s = b.right() - b.width() * 0.02, b.top() + b.height() * 0.02, a.u * 0.55
    stem = QPainterPath(QPointF(x + s * 0.8, y + s * 0.6))
    stem.lineTo(x + s * 0.8, y - s * 2.0)
    stem.quadTo(x + s * 1.4, y - s * 1.5, x + s * 2.0, y - s * 1.1)
    _stroke_with_halo(painter, stem, a.colours["ink"], w)
    painter.setPen(_ink_pen(QColor(255, 255, 255, 190), w))
    painter.setBrush(a.colours["ink"])
    painter.drawEllipse(QPointF(x, y + s * 0.6), s * 0.95, s * 0.7)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(QPointF(x, y + s * 0.6), s * 0.95, s * 0.7)


def _reach(
    a: _Anchor, top: tuple[float, float, float], right: tuple[float, float, float]
) -> tuple[float, float]:
    """(top, right) of a mark beside the top-right of the head: offsets from
    the body's top and right edges in (body size, mark unit, stroke width)."""
    b = a.body
    return (
        b.top() + top[0] * b.height() + top[1] * a.u + top[2] * a.w,
        b.right() + right[0] * b.width() + right[1] * a.u + right[2] * a.w,
    )


# How far each mark beside the top-right of the head reaches up and to the
# right, halo included, from the numbers in its drawing function above. Used
# to move the whole mark inside the window when the body is high (the click
# hop) or wide (squashed while asleep or crouching). The sparkles place each star on its
# own (see _sparkle); the other marks stay well inside.
_REACH: dict[str, Callable[[_Anchor], tuple[float, float]]] = {
    "exclaim": lambda a: _reach(a, (-0.02, -1.4, -1.375), (-0.02, 0.0, 1.375)),
    "question": lambda a: _reach(a, (0.0, -1.44, -1.32), (-0.02, 0.7, 1.32)),
    "dots": lambda a: _reach(a, (0.03, -2.42, -0.5), (-0.14, 2.62, 0.5)),
    "zz": lambda a: _reach(a, (-0.21, -0.5, -1.1), (0.02, 0.5, 1.1)),
    "anger": lambda a: _reach(a, (0.06, -0.71, -1.21), (-0.04, 0.71, 1.21)),
    "note": lambda a: _reach(a, (0.02, -1.1, -1.1), (-0.02, 1.1, 1.1)),
}

_MARKS: dict[str, Callable[[QPainter, _Anchor], None]] = {
    "sparkle": _sparkle,
    "exclaim": _exclaim,
    "question": _question,
    "dots": _dots,
    "zz": _zz,
    "anger": _anger,
    "sweat": _sweat,
    "tear": _tear,
    "note": _note,
}


def draw_mark(
    painter: QPainter,
    art: SkinArt,
    mark: str,
    *,
    strength: float,
    body: QRectF,
    height: float,
    tear_at: QPointF | None = None,
    window: QRectF | None = None,
) -> None:
    """Draw an accent mark beside the head, at ``strength`` opacity. With
    ``window`` (the drawing area), a mark that would reach past its top or
    right edge moves down or left just enough to stay whole."""
    draw = _MARKS.get(mark)
    if draw is None:
        return
    u = height * 0.055
    anchor = _Anchor(body, u, max(1.4, u * 0.32), art.colours, tear_at, window)
    painter.save()
    painter.setOpacity(strength)
    reach = _REACH.get(mark)
    if window is not None and reach is not None:
        top, right = reach(anchor)
        dx = min(0.0, window.right() - _MARK_MARGIN - right)
        dy = max(0.0, window.top() + _MARK_MARGIN - top)
        if dx or dy:
            painter.translate(dx, dy)
    draw(painter, anchor)
    painter.restore()
