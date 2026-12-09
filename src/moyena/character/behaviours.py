"""Ambient behaviour catalogue: what the character may do when nothing else is
going on. No Qt.

Each behaviour is a record, not code paths: duration range, base utility
weight, cooldown, context requirements, how far back it must not repeat, what
happens when it is interrupted, and an animation curve (a pose as a function of
progress). Adding a behaviour means adding one record here.

Two kinds of behaviour:

* base clips (breathe, blink) run continuously between flourishes. Breathe is
  the calm fallback: it is always eligible, so the character can never get
  stuck without something to do.
* flourishes (look_around, stretch, fidget, hop, doze) are optional and spaced
  out by the director (roughly 12-25 s apart at the default personality).
* on-demand clips (arrive) are never chosen by the selector; the app asks for
  them when something happens, here when the user switches app or desktop.

Dozing is the character's own little behaviour. It is not a statement about
the user, who is never assumed to be away.

No behaviour moves the window: every curve changes only the drawing inside it.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from moyena.character.personality import TRAITS
from moyena.character.pose import Pose, breath, bump, smoothstep

# Pose as a function of (progress in [0, 1], seconds since start of the
# overlay's clock, mirrored). ``t`` keeps breathing continuous across clips;
# ``mirrored`` flips left/right so a glance is not always to the same side.
Curve = Callable[[float, float, bool], Pose]

FALLBACK = "breathe"


class Interruption(Enum):
    """What happens to a running clip when it stops being appropriate.

    A higher-priority mode (click, drag, pause, greeting, break offer) always
    cuts any ambient clip at once; the renderer blends out of it. This policy
    covers the softer case where the context changes under a running clip
    (quiet or calm mode switched on, the user starts typing during a doze).
    """

    BLEND_OUT = "blend_out"  # base clips: simply replaced by whatever comes next
    FINISH = "finish"  # short flourish: plays to its end even if now suppressed
    YIELD = "yield"  # ends early, with a blend, as soon as it is suppressed


# Context requirements. Missing context (UNKNOWN) never fails a requirement:
# the character does not assume anything it has not been told.
SCREEN_AVAILABLE = "screen_available"  # the computer is not known to be locked or asleep
NO_RECENT_INPUT = "no_recent_input"  # the user is not known to be typing or moving the mouse
REQUIREMENTS = frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT})


@dataclass(frozen=True, slots=True)
class AmbientBehaviour:
    id: str
    duration: tuple[float, float]  # seconds, drawn uniformly
    base_weight: float
    cooldown: float  # seconds after it starts before it may start again
    curve: Curve
    flourish: bool = True  # False for the base clips that run between flourishes
    requires: frozenset[str] = frozenset()
    min_settled: float = 0.0  # seconds of uninterrupted Ambient before it is eligible
    not_in_last: int = 0  # not among the last N flourishes (base clips: last N clips)
    interruption: Interruption = Interruption.YIELD
    trait: str | None = None  # personality trait that scales the weight
    active_factor: float = 1.0  # context multiplier while the user is active
    idle_factor: float = 1.0  # context multiplier while the user is idle
    quiet_factor: float = 1.0  # multiplier in quiet mode; 0 excludes it
    fast_frames: bool = False  # draw at the active frame rate (big, quick motion)
    on_demand: bool = False  # never chosen by utility; played only when the app asks

    def __post_init__(self) -> None:
        lo, hi = self.duration
        if not 0 < lo <= hi:
            raise ValueError(f"{self.id}: bad duration range {self.duration}")
        if self.base_weight <= 0 or self.cooldown < 0 or self.not_in_last < 0:
            raise ValueError(f"{self.id}: weight must be positive, cooldown and history >= 0")
        if not self.requires <= REQUIREMENTS:
            raise ValueError(f"{self.id}: unknown requirement in {sorted(self.requires)}")
        if self.trait is not None and self.trait not in TRAITS:
            raise ValueError(f"{self.id}: unknown trait {self.trait!r}")
        factors = (self.active_factor, self.idle_factor, self.quiet_factor)
        if min(factors) < 0:
            raise ValueError(f"{self.id}: negative context factor")


# -- animation curves ---------------------------------------------------------------


def _breathe(_p: float, t: float, _m: bool) -> Pose:
    return Pose(0.0, 1.0 + breath(t), "open")


def _blink(_p: float, t: float, _m: bool) -> Pose:
    return Pose(0.0, 1.0 + breath(t), "closed")


def _hold(p: float, rise: float = 0.35) -> float:
    """Envelope that eases up, holds, and eases back down."""
    return smoothstep(min(p, 1.0 - p) / rise)


def _look_around(p: float, t: float, mirrored: bool) -> Pose:
    """Perk up a little and glance to one side, then briefly to the other,
    then settle back."""
    side = -1.0 if mirrored else 1.0
    look = side * (bump(p, 0.04, 0.5) - 0.7 * bump(p, 0.55, 0.92))
    perk = _hold(p, rise=0.15)  # sits up a touch taller while looking
    return Pose(0.0, 1.0 + breath(t), "open", look=look, stretch=1.0 + 0.035 * perk)


def _stretch(p: float, t: float, _m: bool) -> Pose:
    env = _hold(p)
    eyes = "happy" if env > 0.6 else "open"
    return Pose(0.0, 1.0 - 0.04 * env + breath(t) * (1.0 - env), eyes, stretch=1.0 + 0.1 * env)


def _fidget(p: float, t: float, mirrored: bool) -> Pose:
    """A small side-to-side wiggle that dies away."""
    side = -1.0 if mirrored else 1.0
    fade = (1.0 - p) * smoothstep(p / 0.1)
    wiggle = math.sin(p * math.pi * 6.0) * fade
    look = side * 0.4 * math.sin(p * math.pi * 4.0) * fade
    return Pose(0.0, 1.0 + 0.05 * wiggle + breath(t), "open", look=look)


# The hop: (kind, length, value) segments in relative time. "ground" squashes by
# ``value`` and recovers (anticipation, and landing flowing into the next
# take-off); "air" lifts by ``value`` of the window height. Air time grows with
# the square root of the height, as a real hop's does, so the last, lower hop
# is also quicker. The highest hop stays inside the renderer's headroom
# (BOUNCE_FRACTION = 0.15, which the click hop uses in full).
_HOP_HEIGHTS = (0.11, 0.09, 0.05)
_HOP_SEGMENTS: tuple[tuple[str, float, float], ...] = (
    ("ground", 0.5, 0.07),  # anticipation
    ("air", 1.0, _HOP_HEIGHTS[0]),
    ("ground", 0.45, 0.07),  # land, and crouch for the next hop
    ("air", math.sqrt(_HOP_HEIGHTS[1] / _HOP_HEIGHTS[0]), _HOP_HEIGHTS[1]),
    ("ground", 0.45, 0.06),
    ("air", math.sqrt(_HOP_HEIGHTS[2] / _HOP_HEIGHTS[0]), _HOP_HEIGHTS[2]),
    ("ground", 0.8, 0.045),  # last landing, settling back to breathing
)
_HOP_FADE = 0.08  # breathing fades out and back in over this much progress


def _hops(p: float, segments: tuple[tuple[str, float, float], ...]) -> tuple[float, float]:
    """(lift, squash deviation) at progress ``p`` through hop ``segments``.

    Lift is zero on the ground and a half sine in the air (fast at take-off
    and landing, slow at the top), so every segment meets the next at the
    same pose.
    """
    x = min(max(p, 0.0), 1.0) * sum(length for _, length, _ in segments)
    for kind, length, value in segments:
        if x <= length:
            u = x / length
            if kind == "air":
                arc = math.sin(math.pi * u)
                return value * arc, -0.04 * arc  # a little taller in the air
            return 0.0, value * bump(u, 0.0, 1.0)
        x -= length
    return 0.0, 0.0


def _hop(p: float, t: float, _m: bool) -> Pose:
    """Three excited little hops in place, with happy eyes.

    Each hop squashes first (anticipation), springs up, and lands with a
    squash that flows into the next take-off; the hops get lower, so the clip
    settles rather than stops. The window does not move.
    """
    lift, dev = _hops(p, _HOP_SEGMENTS)
    settle = smoothstep(p / _HOP_FADE) * smoothstep((1.0 - p) / _HOP_FADE)
    eyes = "happy" if 0.04 < p < 0.96 else "open"
    return Pose(lift, 1.0 + dev + breath(t) * (1.0 - settle), eyes)


# The arrival, played when the user switches app or desktop and the character
# is seen on the new screen: a deep crouch, one big spring with a stretch, a
# landing squash, a small rebound, then a quick glance to one side and the
# other ("where are we now?"). The highest point stays inside BOUNCE_FRACTION.
_ARRIVE_HEIGHTS = (0.13, 0.045)
_ARRIVE_SEGMENTS: tuple[tuple[str, float, float], ...] = (
    ("ground", 0.55, 0.1),  # crouch
    ("air", 1.0, _ARRIVE_HEIGHTS[0]),
    ("ground", 0.5, 0.1),  # landing squash
    ("air", math.sqrt(_ARRIVE_HEIGHTS[1] / _ARRIVE_HEIGHTS[0]), _ARRIVE_HEIGHTS[1]),
    ("ground", 0.4, 0.04),
)
_ARRIVE_JUMP_END = 0.62  # progress at which the hops are done and the glance starts


def _arrive(p: float, t: float, mirrored: bool) -> Pose:
    p = min(max(p, 0.0), 1.0)
    if p < _ARRIVE_JUMP_END:
        q = p / _ARRIVE_JUMP_END
        lift, dev = _hops(q, _ARRIVE_SEGMENTS)
        air = lift / _ARRIVE_HEIGHTS[0]
        fade = smoothstep(q / 0.1)
        eyes = "wide" if q < 0.12 else "happy"
        stretch = 1.0 + 0.06 * air
        return Pose(lift, 1.0 + dev + breath(t) * (1.0 - fade), eyes, stretch=stretch)
    q = (p - _ARRIVE_JUMP_END) / (1.0 - _ARRIVE_JUMP_END)
    side = -1.0 if mirrored else 1.0
    look = side * (0.8 * bump(q, 0.0, 0.5) - 0.8 * bump(q, 0.45, 0.95))
    back = smoothstep(q / 0.3)  # breathing eases back in
    return Pose(0.0, 1.0 + breath(t) * back, "open", look=look)


def _doze(p: float, t: float, _m: bool) -> Pose:
    """Eyes drift shut, breathing slows and deepens, then a slow wake-up."""
    env = _hold(p, rise=0.12)
    b = breath(t, period=5.0, amplitude=0.03) * env + breath(t) * (1.0 - env)
    eyes = "closed" if 0.08 < p < 0.94 else "open"
    return Pose(0.0, 1.0 + 0.02 * env + b, eyes, stretch=1.0 - 0.03 * env)


# -- the catalogue ------------------------------------------------------------------

_SCREEN = frozenset({SCREEN_AVAILABLE})

CATALOGUE: tuple[AmbientBehaviour, ...] = (
    AmbientBehaviour(
        "breathe",
        duration=(2.5, 6.0),
        base_weight=1.0,
        cooldown=0.0,
        curve=_breathe,
        flourish=False,
        interruption=Interruption.BLEND_OUT,
    ),
    AmbientBehaviour(
        "blink",
        duration=(0.12, 0.22),
        base_weight=2.5,
        cooldown=1.5,
        curve=_blink,
        flourish=False,
        not_in_last=1,  # never two blinks back to back
        interruption=Interruption.BLEND_OUT,
    ),
    AmbientBehaviour(
        "look_around",
        duration=(2.5, 4.5),
        base_weight=1.0,
        cooldown=45.0,
        curve=_look_around,
        requires=_SCREEN,
        not_in_last=1,
        interruption=Interruption.YIELD,
        trait="curiosity",
        active_factor=0.8,
        quiet_factor=0.25,  # quiet mode: rare, but a glance is not much of a distraction
    ),
    AmbientBehaviour(
        "stretch",
        duration=(2.5, 4.0),
        base_weight=0.6,
        cooldown=180.0,
        curve=_stretch,
        requires=_SCREEN,
        min_settled=60.0,
        not_in_last=2,
        interruption=Interruption.YIELD,
        trait="energy",
        active_factor=0.7,
        idle_factor=1.2,
        quiet_factor=0.0,
    ),
    AmbientBehaviour(
        "fidget",
        duration=(1.0, 1.8),
        base_weight=0.7,
        cooldown=60.0,
        curve=_fidget,
        requires=_SCREEN,
        not_in_last=1,
        interruption=Interruption.FINISH,
        trait="energy",
        active_factor=0.6,
        quiet_factor=0.0,
    ),
    AmbientBehaviour(
        "hop",
        duration=(1.6, 2.2),
        base_weight=0.7,
        cooldown=50.0,
        curve=_hop,
        requires=_SCREEN,
        not_in_last=1,
        interruption=Interruption.FINISH,  # stopping mid-air looks broken
        trait="energy",
        active_factor=0.6,  # fewer while the user is busy
        idle_factor=1.2,
        quiet_factor=0.0,
        fast_frames=True,  # 24 fps steps of ~4 % of the height look choppy
    ),
    AmbientBehaviour(
        "doze",
        duration=(10.0, 20.0),
        base_weight=0.5,
        cooldown=300.0,
        curve=_doze,
        requires=frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT}),
        min_settled=120.0,
        not_in_last=2,
        interruption=Interruption.YIELD,
        trait="sleepiness",
        idle_factor=1.6,  # nothing is happening on screen: the character gets drowsy
    ),
    AmbientBehaviour(
        "arrive",
        duration=(1.3, 1.5),
        base_weight=1.0,
        cooldown=4.0,  # a burst of switches plays it once, not once per swipe
        curve=_arrive,
        requires=_SCREEN,
        interruption=Interruption.FINISH,  # stopping mid-air looks broken
        quiet_factor=0.0,  # quiet and calm modes: no arrival
        fast_frames=True,
        on_demand=True,
    ),
)

BY_ID: dict[str, AmbientBehaviour] = {b.id: b for b in CATALOGUE}


def pose_of(behaviour_id: str, progress: float, t: float, mirrored: bool = False) -> Pose:
    """Pose of an ambient behaviour; unknown ids fall back to breathing."""
    behaviour = BY_ID.get(behaviour_id) or BY_ID[FALLBACK]
    return behaviour.curve(progress, t, mirrored)
