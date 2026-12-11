"""Style-agnostic motion maths: easing, an analytic spring, the motion
preferences and the parameter frames a painter reads. No Qt.

Everything here is a pure function of time in milliseconds, so a frame can
be evaluated by a short-lived ``QVariantAnimation`` (``driver.MotionDriver``),
by a test at any instant, or by the clip renderer frame by frame. Nothing
keeps running: a timeline has a fixed duration and its last frame is the
settled state.

A painter (the v3 bubble here, any future visual direction later) only reads
the numbers in ``BubbleFrame``, ``ChipFrame`` and ``CharacterFrame``: scale
and squash about the tail tip, offset, opacity, how far the lobes have
inflated, the tail's length, how much of the full cached artwork is shown,
the content's opacity, word-by-word alpha, a text pulse, and per-pill lift,
press depth and glow.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum

from moyena.appearance.expressions import Expression

# -- easing --------------------------------------------------------------------------


def clamp01(x: float) -> float:
    return min(max(x, 0.0), 1.0)


def progress(t: float, start: float, duration: float) -> float:
    """0 before ``start``, 1 after ``start + duration``, linear between."""
    if duration <= 0:
        return 1.0 if t >= start else 0.0
    return clamp01((t - start) / duration)


def out_cubic(u: float) -> float:
    u = clamp01(u)
    return 1.0 - (1.0 - u) ** 3


def in_cubic(u: float) -> float:
    u = clamp01(u)
    return u * u * u


def out_quad(u: float) -> float:
    u = clamp01(u)
    return 1.0 - (1.0 - u) * (1.0 - u)


def in_quad(u: float) -> float:
    u = clamp01(u)
    return u * u


def smoothstep(u: float) -> float:
    u = clamp01(u)
    return u * u * (3.0 - 2.0 * u)


def bump(u: float) -> float:
    """0 -> 1 -> 0 over [0, 1], smooth at both ends (half a sine wave)."""
    if not 0.0 < u < 1.0:
        return 0.0
    return math.sin(math.pi * u) ** 2


def lerp(a: float, b: float, w: float) -> float:
    return a + (b - a) * w


# -- the spring ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Spring:
    """A unit-mass spring's step response from 0 to 1, in closed form (no
    integration, no state). ``damping`` is the damping ratio (zeta): below 1
    it overshoots by ``overshoot``; 1 is critically damped (no overshoot).
    ``stiffness`` is k in 1/s^2 (omega0 = sqrt(k)). ``duration_ms`` is where
    the animation ends: the response is eased onto exactly 1 there, so the
    last frame is the settled state and nothing has to keep running."""

    damping: float
    stiffness: float
    duration_ms: float

    @property
    def omega(self) -> float:
        return math.sqrt(self.stiffness)

    @property
    def overshoot(self) -> float:
        z = self.damping
        if z >= 1.0:
            return 0.0
        return math.exp(-math.pi * z / math.sqrt(1.0 - z * z))

    def _raw(self, t_ms: float) -> tuple[float, float]:
        """Value and velocity (per second) of the free response."""
        t = max(t_ms, 0.0) / 1000.0
        w, z = self.omega, self.damping
        if z < 1.0:
            wd = w * math.sqrt(1.0 - z * z)
            e = math.exp(-z * w * t)
            x = 1.0 - e * (math.cos(wd * t) + (z * w / wd) * math.sin(wd * t))
            v = e * (w * w / wd) * math.sin(wd * t)
            return x, v
        e = math.exp(-w * t)
        return 1.0 - (1.0 + w * t) * e, w * w * t * e

    def value(self, t_ms: float) -> float:
        if t_ms <= 0.0:
            return 0.0
        if t_ms >= self.duration_ms:
            return 1.0
        x, _ = self._raw(t_ms)
        end, _ = self._raw(self.duration_ms)
        # Land exactly on 1 at the end; the correction is a fraction of a
        # percent, spread smoothly over the whole run.
        return x + (1.0 - end) * smoothstep(t_ms / self.duration_ms)

    def velocity(self, t_ms: float) -> float:
        """Normalised velocity: 1 at the response's fastest moment."""
        if not 0.0 < t_ms < self.duration_ms:
            return 0.0
        _, v = self._raw(t_ms)
        return v / self.peak_velocity

    @property
    def peak_velocity(self) -> float:
        w, z = self.omega, self.damping
        if z < 1.0:
            wd = w * math.sqrt(1.0 - z * z)
            t = math.atan2(wd, z * w) / wd  # where acceleration is 0
            return math.exp(-z * w * t) * (w * w / wd) * math.sin(wd * t)
        return w / math.e  # at t = 1 / omega

    def peak(self, samples: int = 400) -> float:
        """The largest value reached (1 + overshoot, after the landing ease)."""
        return max(self.value(self.duration_ms * i / samples) for i in range(samples + 1))


# -- preferences ------------------------------------------------------------------------


class Variant(Enum):
    NORMAL = "normal"
    CALM = "calm"
    REDUCED = "reduced"


@dataclass(frozen=True, slots=True)
class MotionPrefs:
    """``reduced``: the system's Reduce Motion (macOS accessibility).
    ``calm``: config.character.calm_mode. ``quiet``: config.companion.quiet_mode."""

    reduced: bool = False
    calm: bool = False
    quiet: bool = False

    @property
    def variant(self) -> Variant:
        if self.reduced:
            return Variant.REDUCED  # wins over calm
        if self.calm:
            return Variant.CALM
        return Variant.NORMAL


class BubbleKind(Enum):
    GREETING = "greeting"  # proactive
    CHECK_IN = "check_in"  # proactive
    BREAK = "break"  # proactive
    ACK = "ack"  # the answer to the user's own click


PROACTIVE = frozenset({BubbleKind.GREETING, BubbleKind.CHECK_IN, BubbleKind.BREAK})


def bubble_allowed(kind: BubbleKind, prefs: MotionPrefs) -> bool:
    """Quiet mode shows no proactive bubble at all (the policy already
    refuses them); an acknowledgement only follows the user's own click, so
    it is the one bubble that may still appear (and animate)."""
    return not (prefs.quiet and kind in PROACTIVE)


def anticipation_allowed(kind: BubbleKind, prefs: MotionPrefs) -> bool:
    """Moyena's wind-up before a bubble: only for proactive bubbles, never
    in quiet mode, never with Reduce Motion."""
    return kind in PROACTIVE and not prefs.quiet and prefs.variant is not Variant.REDUCED


CALM_AMPLITUDE = 0.4  # calm mode: every amplitude x 0.4, and no overshoot
REDUCED_FADE_MS = 120.0  # Reduce Motion: opacity fades only, at most this long
REDUCED_EXIT_MS = 100.0


def amplitude(variant: Variant) -> float:
    return {Variant.NORMAL: 1.0, Variant.CALM: CALM_AMPLITUDE, Variant.REDUCED: 0.0}[variant]


# -- frames: what a painter reads -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LobeWave:
    """Lobes inflating in a wave from the tail outwards. A painter ranks its
    lobes by distance from the tail tip (0 nearest, 1 farthest) and asks
    ``amount(rank)`` for each lobe's radius factor (``floor`` .. 1)."""

    elapsed_ms: float
    stagger_ms: float
    duration_ms: float
    waves: int
    floor: float

    def amount(self, rank: float) -> float:
        wave = round(clamp01(rank) * (self.waves - 1))
        u = progress(self.elapsed_ms, wave * self.stagger_ms, self.duration_ms)
        return self.floor + (1.0 - self.floor) * out_cubic(u)

    @property
    def done(self) -> bool:
        return self.elapsed_ms >= (self.waves - 1) * self.stagger_ms + self.duration_ms


@dataclass(frozen=True, slots=True)
class WordWave:
    """Words fading in one after another (never a typewriter: the first
    word is readable at once, the last within about half a second)."""

    elapsed_ms: float
    stagger_ms: float
    duration_ms: float

    def alpha(self, index: int) -> float:
        return out_quad(progress(self.elapsed_ms, index * self.stagger_ms, self.duration_ms))


@dataclass(frozen=True, slots=True)
class ChipFrame:
    lift: float = 0.0  # px up (hover)
    press: float = 0.0  # 0..1 press depth (negative: the release's small pop)
    glow: float = 0.0  # 0..1 halo of the chosen pill
    scale: float = 1.0  # the chosen pill's brief expansion
    opacity: float = 1.0


@dataclass(frozen=True, slots=True)
class BubbleFrame:
    visible: bool = True
    opacity: float = 1.0
    grow: float = 1.0  # uniform scale about the tail tip
    squash: float = 1.0  # > 1 stretched along the axis of emergence, x 1/squash across
    dx: float = 0.0
    dy: float = 0.0
    spread: float = 1.0  # 0: lobes gathered at the tail's base (a droplet), 1: in place
    lobes: LobeWave | None = None  # None: fully inflated
    tail: float = 1.0  # the tail's length factor
    detail: float = 1.0  # 0: the plain growing shape only, 1: the full cached artwork
    content: float = 1.0  # opacity of the text and the pills
    words: WordWave | None = None  # None: every word fully shown
    text_scale: float = 1.0
    chips: tuple[ChipFrame, ...] = ()

    @property
    def settled(self) -> bool:
        return self == SETTLED


SETTLED = BubbleFrame()
HIDDEN = BubbleFrame(visible=False, opacity=0.0)


@dataclass(frozen=True, slots=True)
class CharacterFrame:
    squash: float = 1.0  # Pose.squash (> 1 wider and shorter)
    stretch: float = 1.0  # Pose.stretch
    lift: float = 0.0  # Pose.lift, fraction of the window height
    look: float = 0.0
    expression: Expression = Expression.NEUTRAL  # the face blended towards
    from_expression: Expression = Expression.NEUTRAL
    mix: float = 1.0  # 0: from_expression, 1: expression
    eye_widen: float = 0.0  # added to Face.eye_scale
    brow_raise: float = 0.0  # brows shown and raised by this much
    gaze_y: float = 0.0  # added to Face.gaze_y (> 0 looks down: a nod)
    smile: float = 0.0  # a small closed smile on top


REST = CharacterFrame()


@dataclass(frozen=True, slots=True)
class Frame:
    bubble: BubbleFrame = SETTLED
    ack: BubbleFrame = HIDDEN  # the acknowledgement bubble, after an answer
    character: CharacterFrame = REST


@dataclass(frozen=True)
class Timeline:
    """A finite piece of motion: ``at(t_ms)`` for 0 <= t <= duration_ms."""

    name: str
    duration_ms: float
    at: Callable[[float], Frame]
    notes: dict[str, str] = field(default_factory=dict)

    def end(self) -> Frame:
        return self.at(self.duration_ms)

    def sample(self, step_ms: float) -> list[tuple[float, Frame]]:
        n = max(1, math.ceil(self.duration_ms / step_ms))
        return [
            (min(i * step_ms, self.duration_ms), self.at(min(i * step_ms, self.duration_ms)))
            for i in range(n + 1)
        ]


def with_bubble(frame: Frame, **changes: object) -> Frame:
    return replace(frame, bubble=replace(frame.bubble, **changes))  # type: ignore[arg-type]
