"""The speech bubble's motion, as pure functions of time. No Qt.

Every motion here has a fixed duration and its last frame is exactly the
settled (or gone) state, so the one ``QVariantAnimation`` that plays it
(``speech_bubble``) stops by itself and nothing runs afterwards. The
widget only reads the numbers: ``Look`` (the whole bubble's opacity, size
and squash about the bridge's bead, and the text's opacity) and ``Press``
(one answer drop's press depth, glow and pressed colour).

Three variants (``Motion``):

* normal: the entrance grows the cached artwork from half its size on an
  underdamped spring (damping ratio 0.70, about 4.6 % overshoot of the
  spring, 2.3 % of the size), stretched along the bridge while it moves
  fast (volume kept); readable after about 150 ms, settled at 360 ms. The
  exit deflates back into the bead in 170 ms, ease-in. A pressed answer
  squashes in 75 ms and springs back in 240 ms while it glows (held for
  150 ms).
* calm (``config.character.calm_mode``): every amplitude x 0.4 and no
  overshoot (critically damped springs).
* reduced (the system's Reduce Motion; wins over calm): opacity only, 120 ms
  in and 100 ms out; an answer only changes colour.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


def clamp01(x: float) -> float:
    return min(max(x, 0.0), 1.0)


def progress(t: float, start: float, duration: float) -> float:
    """0 before ``start``, 1 after ``start + duration``, linear between."""
    if duration <= 0:
        return 1.0 if t >= start else 0.0
    return clamp01((t - start) / duration)


def out_quad(u: float) -> float:
    u = clamp01(u)
    return 1.0 - (1.0 - u) * (1.0 - u)


def in_quad(u: float) -> float:
    u = clamp01(u)
    return u * u


def out_cubic(u: float) -> float:
    u = clamp01(u)
    return 1.0 - (1.0 - u) ** 3


def smoothstep(u: float) -> float:
    u = clamp01(u)
    return u * u * (3.0 - 2.0 * u)


def lerp(a: float, b: float, w: float) -> float:
    return a + (b - a) * w


@dataclass(frozen=True, slots=True)
class Spring:
    """A unit-mass spring's step response from 0 to 1, in closed form.
    ``damping`` is the damping ratio (below 1 it overshoots), ``stiffness``
    k in 1/s^2. The response is eased onto exactly 1 at ``duration_ms``, so
    the last frame is the settled state."""

    damping: float
    stiffness: float
    duration_ms: float

    def _raw(self, t_ms: float) -> tuple[float, float]:
        t = max(t_ms, 0.0) / 1000.0
        w, z = math.sqrt(self.stiffness), self.damping
        if z < 1.0:
            wd = w * math.sqrt(1.0 - z * z)
            e = math.exp(-z * w * t)
            x = 1.0 - e * (math.cos(wd * t) + (z * w / wd) * math.sin(wd * t))
            return x, e * (w * w / wd) * math.sin(wd * t)
        e = math.exp(-w * t)
        return 1.0 - (1.0 + w * t) * e, w * w * t * e

    def value(self, t_ms: float) -> float:
        if t_ms <= 0.0:
            return 0.0
        if t_ms >= self.duration_ms:
            return 1.0
        x, _ = self._raw(t_ms)
        end, _ = self._raw(self.duration_ms)
        return x + (1.0 - end) * smoothstep(t_ms / self.duration_ms)

    def speed(self, t_ms: float) -> float:
        """Velocity, 1 at the response's fastest moment."""
        if not 0.0 < t_ms < self.duration_ms:
            return 0.0
        _, v = self._raw(t_ms)
        return v / self._peak_speed()

    def _peak_speed(self) -> float:
        w, z = math.sqrt(self.stiffness), self.damping
        if z < 1.0:
            wd = w * math.sqrt(1.0 - z * z)
            t = math.atan2(wd, z * w) / wd
            return math.exp(-z * w * t) * (w * w / wd) * math.sin(wd * t)
        return w / math.e


ENTER_SPRING = Spring(damping=0.70, stiffness=576.0, duration_ms=360.0)
CALM_SPRING = Spring(damping=1.0, stiffness=576.0, duration_ms=300.0)
RELEASE_SPRING = Spring(damping=0.68, stiffness=900.0, duration_ms=240.0)
CALM_RELEASE = Spring(damping=1.0, stiffness=900.0, duration_ms=200.0)

CALM_AMPLITUDE = 0.4
GROW_FROM = 0.5  # the entrance grows the artwork from half its size
STRETCH = 0.06  # along the bridge at full speed (x 1/1.06 across)
FADE_IN_MS = 90.0
CONTENT_FROM_MS = 60.0  # the text comes in once the jelly is most of the way there
CONTENT_MS = 140.0
EXIT_MS = 170.0
EXIT_GROW_TO = 0.3
EXIT_SQUASH = 0.05
EXIT_CONTENT_MS = 60.0
EXIT_FADE_FROM = 0.45  # the jelly fades over the last 55 % of the exit
REDUCED_IN_MS = 120.0
REDUCED_OUT_MS = 100.0

PRESS_MS = 75.0  # a pressed drop squashes this fast ...
PRESS_DEPTH = 0.07  # ... this much shorter (and 1 / (1 - depth) wider)
PRESS_DROP = 1.0  # px lower at full depth
GLOW_IN_MS = 120.0
GLOW_HOLD_MS = 150.0
GLOW_OUT_MS = 160.0
REDUCED_TINT_MS = 200.0  # Reduce Motion: the pressed colour holds this long ...
REDUCED_TINT_OUT_MS = 100.0  # ... and fades this fast
HANDOFF_MS = 200.0  # from a press to the question's exit (the answer is recorded at once)


class Motion(Enum):
    NORMAL = "normal"
    CALM = "calm"
    REDUCED = "reduced"


def motion_for(*, reduce_motion: bool, calm: bool) -> Motion:
    """Reduce Motion wins over calm mode."""
    if reduce_motion:
        return Motion.REDUCED
    return Motion.CALM if calm else Motion.NORMAL


def amplitude(motion: Motion) -> float:
    return {Motion.NORMAL: 1.0, Motion.CALM: CALM_AMPLITUDE, Motion.REDUCED: 0.0}[motion]


@dataclass(frozen=True, slots=True)
class Look:
    """The whole bubble on one frame. ``grow`` scales it about the bead (the
    end of the bridge, at Moyena); ``squash`` > 1 stretches it along the
    bridge and by 1 / squash across (volume kept); ``content`` is the text's
    opacity on top of ``opacity``."""

    opacity: float = 1.0
    grow: float = 1.0
    squash: float = 1.0
    content: float = 1.0


SETTLED = Look()
GONE = Look(opacity=0.0, grow=1.0, squash=1.0, content=0.0)


def enter_ms(motion: Motion, start: Look | None = None) -> float:
    if motion is Motion.REDUCED:
        o0 = 0.0 if start is None else start.opacity
        return max(1.0, REDUCED_IN_MS * (1.0 - o0))
    spring = ENTER_SPRING if motion is Motion.NORMAL else CALM_SPRING
    return max(spring.duration_ms, CONTENT_FROM_MS + CONTENT_MS)


def enter(t: float, motion: Motion, start: Look | None = None) -> Look:
    """The entrance at ``t`` ms. ``start``: the look on screen when an exit
    was interrupted by a new line (it grows back from there)."""
    total = enter_ms(motion, start)
    if t >= total:
        return SETTLED
    if motion is Motion.REDUCED:
        o0 = 0.0 if start is None else start.opacity
        return Look(opacity=lerp(o0, 1.0, out_quad(progress(t, 0.0, total))))
    a = amplitude(motion)
    spring = ENTER_SPRING if motion is Motion.NORMAL else CALM_SPRING
    x = spring.value(t)
    g0 = 1.0 - a * (1.0 - GROW_FROM) if start is None else start.grow
    o0 = 0.0 if start is None else start.opacity
    c0 = 0.0 if start is None else start.content
    # A resumed entrance has less far to go: it stretches less.
    reach = min(1.0, max(0.0, 1.0 - g0) / (a * (1.0 - GROW_FROM)))
    return Look(
        opacity=lerp(o0, 1.0, out_quad(progress(t, 0.0, FADE_IN_MS))),
        grow=lerp(g0, 1.0, x),
        squash=1.0 + STRETCH * a * spring.speed(t) * reach,
        content=lerp(c0, 1.0, out_quad(progress(t, CONTENT_FROM_MS * (1.0 - c0), CONTENT_MS))),
    )


def leave_ms(motion: Motion, start: Look = SETTLED) -> float:
    if motion is Motion.REDUCED:
        return max(1.0, REDUCED_OUT_MS * start.opacity)
    return EXIT_MS * max(0.45, start.opacity)


def leave(t: float, motion: Motion, start: Look = SETTLED) -> Look:
    """Deflating back into the bead: quicker than the entrance, ease-in,
    from ``start`` (the look on screen when it was dismissed)."""
    total = leave_ms(motion, start)
    if t >= total:
        return GONE
    u = progress(t, 0.0, total)
    if motion is Motion.REDUCED:
        return Look(opacity=start.opacity * (1.0 - in_quad(u)), content=start.content)
    a = amplitude(motion)
    grow_to = 1.0 - a * (1.0 - EXIT_GROW_TO)
    fade = in_quad(progress(t, total * EXIT_FADE_FROM, total * (1.0 - EXIT_FADE_FROM)))
    return Look(
        opacity=start.opacity * (1.0 - fade),
        grow=lerp(start.grow, start.grow * grow_to, in_quad(u)),
        squash=start.squash + EXIT_SQUASH * a * in_quad(u),
        content=start.content * (1.0 - out_quad(progress(t, 0.0, EXIT_CONTENT_MS))),
    )


def peak_size(samples: int = 720) -> float:
    """The largest scale along the bridge any entrance frame reaches
    (grow x squash): the room the window keeps on its far side."""
    total = enter_ms(Motion.NORMAL)
    best = 1.0
    for i in range(samples + 1):
        look = enter(total * i / samples, Motion.NORMAL)
        best = max(best, look.grow * look.squash, look.grow / look.squash)
    return best


@dataclass(frozen=True, slots=True)
class Press:
    """One answer drop on one frame. ``depth`` 1 is fully pressed (shorter,
    wider, a pixel lower); negative is the release's small pop. ``glow`` is
    the chosen drop's halo, ``tint`` its pressed colour (Reduce Motion)."""

    depth: float = 0.0
    glow: float = 0.0
    tint: float = 0.0

    def scale(self) -> tuple[float, float]:
        """(x, y) scale of the drop about its centre."""
        sy = 1.0 - PRESS_DEPTH * self.depth
        return 1.0 / sy, sy

    def offset(self) -> float:
        return PRESS_DROP * self.depth


RELEASED = Press()


def press_ms(motion: Motion) -> float:
    if motion is Motion.REDUCED:
        return REDUCED_TINT_MS + REDUCED_TINT_OUT_MS
    spring = RELEASE_SPRING if motion is Motion.NORMAL else CALM_RELEASE
    return max(PRESS_MS + spring.duration_ms, GLOW_IN_MS + GLOW_HOLD_MS + GLOW_OUT_MS)


def press(t: float, motion: Motion) -> Press:
    """A drop pressed at 0 ms: squash, spring back, glow; then at rest."""
    if t >= press_ms(motion):
        return RELEASED
    if motion is Motion.REDUCED:
        return Press(tint=1.0 - progress(t, REDUCED_TINT_MS, REDUCED_TINT_OUT_MS))
    a = amplitude(motion)
    spring = RELEASE_SPRING if motion is Motion.NORMAL else CALM_RELEASE
    depth = out_quad(t / PRESS_MS) if t < PRESS_MS else 1.0 - spring.value(t - PRESS_MS)
    glow = out_cubic(progress(t, 0.0, GLOW_IN_MS)) * (
        1.0 - progress(t, GLOW_IN_MS + GLOW_HOLD_MS, GLOW_OUT_MS)
    )
    return Press(depth=depth * a, glow=glow)
