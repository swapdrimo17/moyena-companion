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
* activities (newspaper, tea, a nap in a nightcap, ...) are the longer
  flourishes, 10-36 s each, with a prop. They make up most of her day; the
  small ones above fill in while the activities are on cooldown. Their curves
  are in ``activity_curves``, their props in ``moyena.ui.props`` under the
  same id. How often they come is a preference (``ACTIVITY_FREQUENCIES``).
* explore (Phase 5B) is a flourish like the others, but it is the one clip
  that lets the window move: while it plays, the overlay runs a short trip
  planned by ``moyena.character.locomotion``. It is turned off (stationary)
  unless the user chooses "Explore a Little".

What suits the moment is data too: ``Fit`` holds one multiplier per known
fact (a guess that a video is on, the kind of app in front, the hour, a long
stretch of work). A fact that is not known never changes anything.

Dozing is the character's own little behaviour. It is not a statement about
the user, who is never assumed to be away.

No curve moves the window: every curve changes only the drawing inside it.
Explore's movement comes from the locomotion controller, not from its curve.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum

from moyena.awareness.model import AppCategory
from moyena.character import activity_curves as act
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
# The one requirement that must be known to hold: nobody checks the clock
# without something to wait for.
PROMISE_PENDING = "promise_pending"  # she said she would check back, and has not yet
REQUIREMENTS = frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT, PROMISE_PENDING})


@dataclass(frozen=True, slots=True)
class Fit:
    """How well a behaviour suits the moment: one multiplier for each fact, 1
    where nothing is said. Only facts that are known count, so with everything
    unknown the result is 1. The selector drops a behaviour whose multipliers
    come out below ``utility.MISFIT``."""

    watching: float = 1.0  # the screen is kept awake with no input
    long_stretch: float = 1.0  # the user has been active for a long while
    categories: Mapping[AppCategory, float] = field(default_factory=dict)
    # (from hour, up to but not including, multiplier); may wrap past midnight.
    hours: tuple[tuple[int, int, float], ...] = ()

    def __post_init__(self) -> None:
        factors = [self.watching, self.long_stretch, *self.categories.values()]
        factors += [factor for _, _, factor in self.hours]
        if min(factors) < 0:
            raise ValueError("a fit is a multiplier and cannot be negative")
        if any(not 0 <= h <= 24 for start, end, _ in self.hours for h in (start, end)):
            raise ValueError("fit hours run from 0 to 24")

    def multiplier(
        self,
        *,
        watching: bool = False,
        category: AppCategory | None = None,
        hour: int | None = None,
        long_stretch: bool = False,
    ) -> float:
        m = self.watching if watching else 1.0
        if long_stretch:
            m *= self.long_stretch
        if category is not None:
            m *= self.categories.get(category, 1.0)
        if hour is not None:
            for start, end, factor in self.hours:
                inside = start <= hour < end if start < end else hour >= start or hour < end
                if inside:
                    m *= factor
        return m


NEUTRAL_FIT = Fit()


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
    fast_frames: bool = False  # draw at the active frame rate (big, quick motion)
    on_demand: bool = False  # never chosen by utility; played only when the app asks
    fit: Fit = NEUTRAL_FIT  # what else in the surroundings makes it more or less likely
    activity: bool = False  # one of the longer clips with a prop
    leaps: bool = False  # off the ground by itself: follows the hop preference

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
        factors = (self.active_factor, self.idle_factor)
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


# The arrival, played the moment the user switches app or desktop: one jump
# straight away (no crouch first, so there is no visible delay), a landing
# squash, and back to rest. The maintainer asked for "one jump immediately". The highest
# point stays inside BOUNCE_FRACTION.
_ARRIVE_HEIGHT = 0.13
_ARRIVE_SEGMENTS: tuple[tuple[str, float, float], ...] = (
    ("air", 1.0, _ARRIVE_HEIGHT),
    ("ground", 0.45, 0.09),  # landing squash, easing back to rest
)


def _arrive(p: float, t: float, _m: bool) -> Pose:
    p = min(max(p, 0.0), 1.0)
    lift, dev = _hops(p, _ARRIVE_SEGMENTS)
    stretch = 1.0 + 0.06 * (lift / _ARRIVE_HEIGHT)  # a little taller in the air
    settle = smoothstep(p / 0.06) * smoothstep((1.0 - p) / 0.15)
    eyes = "happy" if 0.02 < p < 0.96 else "open"
    return Pose(lift, 1.0 + dev + breath(t) * (1.0 - settle), eyes, stretch=stretch)


def _explore(_p: float, t: float, _m: bool) -> Pose:
    """Plain breathing: the roll, gaze and hop of an exploration are layered on
    by the locomotion controller, which knows where the window is going."""
    return Pose(0.0, 1.0 + breath(t), "open")


def _doze(p: float, t: float, _m: bool) -> Pose:
    """Eyes drift shut, breathing slows and deepens, then a slow wake-up."""
    env = _hold(p, rise=0.12)
    b = breath(t, period=5.0, amplitude=0.03) * env + breath(t) * (1.0 - env)
    eyes = "closed" if 0.08 < p < 0.94 else "open"
    return Pose(0.0, 1.0 + 0.02 * env + b, eyes, stretch=1.0 - 0.03 * env)


# -- the catalogue ------------------------------------------------------------------

_SCREEN = frozenset({SCREEN_AVAILABLE})
_NOT_TYPING = frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT})
_C = AppCategory
_OUT = 0.05  # a fit that rules a behaviour out (see ``utility.MISFIT``)

# Seated ones are welcome while the user types; the rest hold back, and the ones
# that fly about wait until the hands rest (``_NOT_TYPING``).
ACTIVITY_COOLDOWN = 900.0  # never the same one twice in a quarter of an hour
_SEATED = 1.4
_ASIDE = 0.4


def _activity(
    behaviour_id: str,
    curve: Curve,
    seconds: tuple[float, float],
    fit: Fit,
    *,
    weight: float = 1.0,
    active: float = _ASIDE,
    idle: float = 1.0,
    requires: frozenset[str] = _SCREEN,
    trait: str | None = None,
    cooldown: float = ACTIVITY_COOLDOWN,
) -> AmbientBehaviour:
    """An activity record. What they share: at least a quarter of an hour
    before the same one again, a moment of calm before the first one, and giving way at once when
    the moment changes."""
    return AmbientBehaviour(
        behaviour_id,
        duration=seconds,
        base_weight=weight,
        cooldown=cooldown,
        curve=curve,
        requires=requires,
        min_settled=10.0,  # not straight after a click, a drag or a bubble
        not_in_last=3,
        interruption=Interruption.YIELD,
        trait=trait,
        active_factor=active,
        idle_factor=idle,
        fit=fit,
        activity=True,
    )


_ACTIVITIES: tuple[AmbientBehaviour, ...] = (
    _activity(
        "newspaper",
        act.newspaper,
        (28.0, 38.0),
        Fit(
            watching=0.4,
            categories={_C.BROWSER: 2.5, _C.DOCUMENTS: 2.0},
            hours=((5, 10, 3.0), (22, 5, 0.4)),
        ),
        active=_SEATED,
    ),
    _activity(
        "phone_chat",
        act.phone_chat,
        (24.0, 34.0),
        Fit(watching=_OUT, categories={_C.MESSAGING: 4.0}, hours=((18, 22, 1.8), (22, 7, _OUT))),
        idle=1.5,
    ),
    _activity(
        "handheld",
        act.handheld,
        (24.0, 34.0),
        Fit(watching=0.4, categories={_C.GAMES: 4.0}, hours=((18, 22, 2.0), (22, 5, 0.5))),
        idle=1.5,
    ),
    _activity(
        "popcorn",
        act.popcorn,
        (25.0, 36.0),
        Fit(watching=10.0, categories={_C.MEDIA: 3.0}, hours=((5, 12, 0.5),)),
        weight=0.7,  # a treat, unless something may be on
    ),
    _activity(
        "tea",
        act.tea,
        (20.0, 28.0),
        Fit(
            watching=2.0,
            long_stretch=3.0,
            categories={_C.CODE: 2.0},
            hours=((5, 10, 2.0), (22, 5, 1.8)),
        ),
        active=_SEATED,
    ),
    _activity(
        "book",
        act.book,
        (28.0, 38.0),
        Fit(
            watching=0.5,
            categories={_C.DOCUMENTS: 3.0, _C.BROWSER: 2.0},
            hours=((18, 22, 2.0), (22, 5, 1.8)),
        ),
        active=_SEATED,
    ),
    _activity(
        "headphones",
        act.headphones,
        (28.0, 38.0),
        Fit(watching=2.0, categories={_C.CODE: 2.5, _C.MEDIA: 3.0}),
        active=_SEATED,
    ),
    _activity(
        "laptop",
        act.laptop,
        (28.0, 38.0),
        Fit(
            watching=_OUT,
            categories={_C.CODE: 4.0, _C.CHAT_AI: 3.0},
            hours=((22, 5, 0.4),),
        ),
        active=_SEATED,
    ),
    _activity(
        "ball",
        act.ball,
        (14.0, 22.0),
        Fit(watching=_OUT, hours=((12, 17, 2.0), (22, 5, 0.25))),
        idle=1.6,
        requires=_NOT_TYPING,
        trait="energy",
    ),
    _activity(
        "bubbles",
        act.bubbles,
        (18.0, 26.0),
        Fit(watching=_OUT, hours=((22, 5, 0.3),)),
        idle=1.5,
        requires=_NOT_TYPING,
    ),
    _activity(
        "plant",
        act.plant,
        (16.0, 24.0),
        Fit(watching=0.4, hours=((5, 10, 3.0), (22, 5, 0.2))),
        weight=0.8,
    ),
    _activity(
        "nightcap",
        act.nightcap,
        (26.0, 36.0),
        Fit(watching=2.0, hours=((22, 5, 5.0), (5, 12, _OUT), (12, 22, 0.4))),
        idle=1.6,
        trait="sleepiness",
    ),
    _activity(
        "paper_plane",
        act.paper_plane,
        (12.0, 17.0),
        Fit(watching=_OUT, hours=((12, 17, 2.0), (22, 5, 0.25))),
        idle=1.5,
        requires=_NOT_TYPING,
    ),
    _activity(
        "sketch",
        act.sketch,
        (28.0, 38.0),
        Fit(
            watching=0.5,
            categories={_C.DESIGN: 4.0, _C.CHAT_AI: 2.0},
            hours=((12, 17, 2.0), (22, 5, 0.6)),
        ),
        active=_SEATED,
        trait="curiosity",
    ),
    _activity(
        "telescope",
        act.telescope,
        (22.0, 32.0),
        Fit(watching=0.5, hours=((22, 5, 4.0), (5, 18, _OUT))),
        weight=0.8,
        trait="curiosity",
    ),
    _activity(
        "clock",
        act.clock,
        (10.0, 14.0),
        Fit(),
        weight=12.0,  # soon after she promised to check back, and once per promise
        active=1.0,
        requires=frozenset({SCREEN_AVAILABLE, PROMISE_PENDING}),
        cooldown=4 * 3600.0,  # the director forgets it when a new promise is made
    ),
)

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
        fit=Fit(watching=0.6),
    ),
    AmbientBehaviour(
        "stretch",
        duration=(2.5, 4.0),
        base_weight=1.0,
        cooldown=180.0,
        curve=_stretch,
        requires=_SCREEN,
        min_settled=60.0,
        not_in_last=2,
        interruption=Interruption.YIELD,
        trait="energy",
        active_factor=0.7,
        idle_factor=1.2,
        fit=Fit(watching=0.6, long_stretch=5.0),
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
        fit=Fit(watching=0.5),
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
        fast_frames=True,  # 24 fps steps of ~4 % of the height look choppy
        fit=Fit(watching=_OUT, hours=((22, 5, 0.4),)),
    ),
    AmbientBehaviour(
        "doze",
        duration=(10.0, 20.0),
        base_weight=1.2,
        cooldown=300.0,
        curve=_doze,
        requires=frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT}),
        min_settled=120.0,
        not_in_last=2,
        interruption=Interruption.YIELD,
        trait="sleepiness",
        idle_factor=1.6,  # nothing is happening on screen: the character gets drowsy
        fit=Fit(hours=((22, 5, 3.0),)),
    ),
    AmbientBehaviour(
        "arrive",
        duration=(0.55, 0.65),
        base_weight=1.0,
        cooldown=1.0,  # one swipe sends two notifications; this plays it once
        curve=_arrive,
        requires=_SCREEN,
        interruption=Interruption.FINISH,  # stopping mid-air looks broken
        fast_frames=True,
        on_demand=True,
    ),
    # -- Phase 5B: autonomous movement (off unless the user opts in) ----------
    AmbientBehaviour(
        "explore",
        duration=(7.0, 10.0),  # the trip is planned to fit inside the clip
        base_weight=0.5,
        cooldown=360.0,  # "normal" in EXPLORE_FREQUENCIES
        curve=_explore,
        # Never while the user types or moves the mouse,
        # never on a locked screen.
        requires=frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT}),
        min_settled=30.0,  # not straight after a drag, a click or a pause
        not_in_last=2,
        interruption=Interruption.YIELD,  # quiet or calm mode: it settles at once
        trait="curiosity",
        fit=Fit(watching=_OUT),
    ),
    *_ACTIVITIES,
)

BY_ID: dict[str, AmbientBehaviour] = {b.id: b for b in CATALOGUE}

# How often the character hops, a user preference. Each level is the hop's
# (base weight, cooldown in seconds); "off" takes it out of selection. "normal"
# is the Phase 4 tuning. The arrival jump has its own on/off preference.
HOP_FREQUENCIES: dict[str, tuple[float, float] | None] = {
    "off": None,
    "fewer": (0.4, 120.0),
    "normal": (0.7, 50.0),
    "more": (1.0, 30.0),
}
DEFAULT_HOP_FREQUENCY = "normal"

# How often she is busy with something of her own, a user preference. Each
# level scales an activity's (base weight, cooldown); "off" leaves only the
# small flourishes.
ACTIVITY_FREQUENCIES: dict[str, tuple[float, float] | None] = {
    "off": None,
    "now_and_then": (0.25, 2.5),
    "often": (1.0, 1.0),
}
DEFAULT_ACTIVITY_FREQUENCY = "often"
ACTIVITIES = frozenset(b.id for b in _ACTIVITIES)


def activity_for(behaviour_id: str, level: str) -> AmbientBehaviour:
    """An activity's record for a frequency level (unchanged for "off", which
    the director excludes instead)."""
    return tuned_activity(BY_ID[behaviour_id], level)


def tuned_activity(record: AmbientBehaviour, level: str) -> AmbientBehaviour:
    """``record``, an activity of any catalogue, for a frequency level."""
    tuning = ACTIVITY_FREQUENCIES[level]
    if tuning is None:
        return record
    weight, cooldown = tuning
    return replace(
        record, base_weight=record.base_weight * weight, cooldown=record.cooldown * cooldown
    )


# -- Phase 5B: how often the character explores, when movement is on ------------
# (base weight, cooldown in seconds) per level. Movement itself is on or off
# ("stationary", the default, takes explore out of selection).
EXPLORE = "explore"
EXPLORE_FREQUENCIES: dict[str, tuple[float, float]] = {
    "fewer": (0.3, 900.0),  # at most 4 an hour
    "normal": (0.5, 360.0),  # at most 10 an hour, fewer while the user is busy
    "more": (0.8, 180.0),
}
DEFAULT_EXPLORE_FREQUENCY = "normal"


def explore_for(level: str, record: AmbientBehaviour | None = None) -> AmbientBehaviour:
    """The explore record (or the character's own) for a frequency level."""
    weight, cooldown = EXPLORE_FREQUENCIES[level]
    return replace(record or BY_ID[EXPLORE], base_weight=weight, cooldown=cooldown)


def hop_for(level: str) -> AmbientBehaviour:
    """The hop record for a frequency level (unchanged for "off", which the
    director excludes instead)."""
    tuning = HOP_FREQUENCIES[level]
    if tuning is None:
        return BY_ID["hop"]
    weight, cooldown = tuning
    return replace(BY_ID["hop"], base_weight=weight, cooldown=cooldown)


def tuned_leap(record: AmbientBehaviour, level: str) -> AmbientBehaviour:
    """``record``, another catalogue's hop or leap, for a hop frequency level:
    as much more or less often than usual as the hop itself."""
    tuning, usual = HOP_FREQUENCIES[level], HOP_FREQUENCIES[DEFAULT_HOP_FREQUENCY]
    if tuning is None or usual is None or tuning == usual:
        return record
    return replace(
        record,
        base_weight=record.base_weight * tuning[0] / usual[0],
        cooldown=record.cooldown * tuning[1] / usual[1],
    )


def pose_of(behaviour_id: str, progress: float, t: float, mirrored: bool = False) -> Pose:
    """Pose of an ambient behaviour; unknown ids fall back to breathing."""
    behaviour = BY_ID.get(behaviour_id) or BY_ID[FALLBACK]
    return behaviour.curve(progress, t, mirrored)
