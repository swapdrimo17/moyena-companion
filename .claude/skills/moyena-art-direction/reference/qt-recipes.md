# Qt recipes for Moyena art direction

Small, typed PySide6 patterns that follow `../SKILL.md`. They are starting
points for code under `experiments/art/`; production code changes only after
Rimo approves a direction.

## 1. Curves

```python
from PySide6.QtCore import QEasingCurve, QPointF


def bezier_curve(x1: float, y1: float, x2: float, y2: float) -> QEasingCurve:
    """The Qt twin of CSS cubic-bezier(x1, y1, x2, y2)."""
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1.0, 1.0))
    return curve


STRONG_OUT = bezier_curve(0.23, 1.0, 0.32, 1.0)  # entrances
CALM = bezier_curve(0.4, 0.0, 0.2, 1.0)  # calm mode, slow moves


def back_out(overshoot: float) -> QEasingCurve:
    """OutBack; overshoot 0.6 -> ~1 %, 1.0 -> ~4 %, 1.3 -> ~6 %, 1.70158 -> ~10 %."""
    curve = QEasingCurve(QEasingCurve.Type.OutBack)
    curve.setOvershoot(overshoot)
    return curve
```

## 2. A damped spring that stops

```python
import math

from PySide6.QtCore import QObject, QVariantAnimation, Signal


def spring(t: float, zeta: float, period: float) -> float:
    """Underdamped spring from 0 to 1 after t seconds (0 < zeta < 1)."""
    w = 2.0 * math.pi / period
    wd = w * math.sqrt(1.0 - zeta * zeta)
    return 1.0 - math.exp(-zeta * w * t) * (math.cos(wd * t) + (zeta * w / wd) * math.sin(wd * t))


def settle_seconds(zeta: float, period: float, tolerance: float = 0.005) -> float:
    return -math.log(tolerance) / (zeta * 2.0 * math.pi / period)


class SpringDriver(QObject):
    """Emits progress 0 -> 1 (with overshoot) for a fixed time, then stops."""

    progress = Signal(float)

    def __init__(self, zeta: float = 0.7, period: float = 0.32, parent: QObject | None = None):
        super().__init__(parent)
        self._zeta, self._period = zeta, period
        self._seconds = settle_seconds(zeta, period)
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(round(self._seconds * 1000))
        self._anim.valueChanged.connect(self._on_value)
        self._anim.finished.connect(lambda: self.progress.emit(1.0))  # exact rest

    def start(self) -> None:
        self._anim.stop()
        self._anim.start()

    def _on_value(self, value: object) -> None:
        t = float(value) * self._seconds  # type: ignore[arg-type]
        self.progress.emit(spring(t, self._zeta, self._period))
```

Use the progress to interpolate the bubble's scale (`0.90 + 0.10 * p`) and
a volume-preserving squash from the overshoot: `a = 0.65 * (p - 1.0)`,
`sx = 1 + a`, `sy = 1 / (1 + a)` (about 3 % at the 4.6 % peak of zeta 0.7).
The animation stops by itself; nothing else is running afterwards.

## 3. Interrupting from the current value

Keep the painted value in a field. On a new target: stop the running
animation, set `start = self._current`, `end = target`, restart. Never jump
back to the previous animation's end value.

## 4. Cached painting with devicePixelRatio

```python
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPixmap


def render_cached(size: tuple[int, int], dpr: float, draw: Callable[[QPainter], None]) -> QPixmap:
    w, h = size  # logical pixels
    pm = QPixmap(round(w * dpr), round(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw(p)  # logical coordinates
    p.end()
    return pm


def paint_animated(
    p: QPainter, pm: QPixmap, anchor_x: float, anchor_y: float, sx: float, sy: float, opacity: float
) -> None:
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setOpacity(opacity)
    p.translate(anchor_x, anchor_y)  # tail tip
    p.scale(sx, sy)
    p.translate(-anchor_x, -anchor_y)
    p.drawPixmap(0, 0, pm)
```

Rebuild the pixmap only when (size, side, tone, theme, dpr, seed) changes.

## 5. Hit-testing that matches drawing

Store `self._body_path` (body + tail, logical coordinates, settled geometry)
and one `QPainterPath` per pill. In `mousePressEvent`:
pill hit -> answer; else `self._body_path.contains(pos)` -> dismiss; else
ignore. Use the same path objects the painter filled.

## 6. Reduced motion on macOS

`NSWorkspace.sharedWorkspace.accessibilityDisplayShouldReduceMotion` is a
`BOOL` property. Read it through the project's existing ctypes Objective-C
helper in `moyena.ui.macos` (an `objc_msgSend` call with `restype` set to
`ctypes.c_bool`), off macOS return `False`. It needs no Accessibility
(TCC) permission. Read it when a bubble is about to show; if live updates
are wanted, observe `NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification`
on the workspace's notification centre rather than polling.

## 7. Seeded variation without user data

```python
import random
import zlib


def shape_rng(tone: str, template_id: str, width_bucket: int) -> random.Random:
    key = f"{tone}|{template_id}|{width_bucket}".encode()
    return random.Random(zlib.crc32(key))
```

Never seed from the message text if it can contain anything the user typed,
and never from time.

## 8. Checking that nothing repaints when idle

In a test (offscreen platform): show the bubble, let the entrance finish
(`QTest.qWait(duration + 50)`), count `paintEvent` calls for the next
500 ms with an event filter, and assert zero; assert the animation's
`state()` is `QAbstractAnimation.State.Stopped`.
