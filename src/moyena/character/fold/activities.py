"""The register of FOLD's 36 activities, and when each one fits. No Qt.

Every activity of the reference sheet has a row here, with the number, name
and group it has there. A row with a ``score`` can be played; the others are
planned and are never chosen, shown in a menu or offered anywhere. To add
one: write its performance, then fill in its row.

``record`` is the same ``AmbientBehaviour`` the other skins use, so the
ambient director applies the same rules to FOLD as to everyone: cooldowns,
no recent repeats, the hour, the kind of app in front, and silence in quiet
or calm mode, on a call or behind a locked screen. A row without a record
(natural idle) is not chosen by the director: ``life`` plays it all the time.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from moyena.appearance.schema import Skin
from moyena.awareness.model import AppCategory
from moyena.character.behaviours import (
    BY_ID,
    CATALOGUE,
    NO_RECENT_INPUT,
    SCREEN_AVAILABLE,
    AmbientBehaviour,
    Fit,
    Interruption,
)
from moyena.character.fold import performances as play
from moyena.character.fold.stage import Score
from moyena.character.pose import Pose, breath

__all__ = ["ACTIVITIES", "FOLD_CATALOGUE", "SCORES", "Activity", "catalogue_for", "implemented"]

GROUPS = (
    "Hello & attention",
    "Feelings",
    "At the desk",
    "In motion",
    "Little reminders",
    "After hours",
)

_SCREEN = frozenset({SCREEN_AVAILABLE})
_NOT_TYPING = frozenset({SCREEN_AVAILABLE, NO_RECENT_INPUT})
_C = AppCategory
_OUT = 0.05  # rules a behaviour out (see ``utility.MISFIT``)


def _breathing(_p: float, t: float, _m: bool) -> Pose:
    """What another skin would show for one of these clips."""
    return Pose(0.0, 1.0 + breath(t), "open")


def _record(
    behaviour_id: str,
    seconds: tuple[float, float],
    weight: float,
    cooldown: float,
    *,
    fit: Fit,
    active: float = 0.5,
    idle: float = 1.0,
    requires: frozenset[str] = _SCREEN,
    settled: float = 10.0,
    trait: str | None = None,
    fast: bool = True,
    activity: bool = False,
    leaps: bool = False,
) -> AmbientBehaviour:
    return AmbientBehaviour(
        behaviour_id,
        duration=seconds,
        base_weight=weight,
        cooldown=cooldown,
        curve=_breathing,
        requires=requires,
        min_settled=settled,
        not_in_last=2,
        # A jump that is cut short still lands: see ``springs.Air``.
        interruption=Interruption.YIELD,
        trait=trait,
        active_factor=active,
        idle_factor=idle,
        fast_frames=fast,
        fit=fit,
        activity=activity,
        leaps=leaps,
    )


@dataclass(frozen=True, slots=True)
class Activity:
    number: int  # as on the reference sheet, 1 to 36
    name: str
    score: Score | None = None
    record: AmbientBehaviour | None = None
    key: float = 0.5  # the share of its length whose pose says it best

    @property
    def group(self) -> str:
        return GROUPS[(self.number - 1) // 6]

    @property
    def id(self) -> str:
        words = "".join(c if c.isalnum() else " " for c in self.name.lower()).split()
        return "fold_" + "_".join(words)


HELLO = _record(
    "fold_hello_there",
    (2.7, 3.4),
    0.35,
    1500.0,  # a wave out of the blue is a treat
    fit=Fit(watching=_OUT, hours=((5, 11, 2.0), (22, 5, 0.3))),
)
ALL_EARS = _record(
    "fold_all_ears",
    (3.4, 4.6),
    1.0,
    150.0,
    fit=Fit(watching=0.6, categories={_C.MEDIA: 2.0, _C.MESSAGING: 1.6}),
    trait="curiosity",
    active=0.7,
    fast=False,  # she holds still to listen
)
HAPPY_HOPS = _record(
    "fold_happy_hops",
    (3.2, 3.9),
    0.7,
    240.0,
    fit=Fit(watching=_OUT, hours=((22, 5, 0.3),)),
    trait="energy",
    leaps=True,
)
GIGGLES = _record(
    "fold_the_giggles",
    (3.4, 4.6),
    0.6,
    300.0,
    fit=Fit(watching=0.7, hours=((22, 5, 0.4),)),
)
PAGE_TURN = _record(
    "fold_page_turn",
    (24.0, 38.0),
    1.6,
    600.0,
    fit=Fit(
        watching=0.6,
        long_stretch=3.0,  # company for a long session
        categories={_C.DOCUMENTS: 2.0, _C.BROWSER: 1.6, _C.CODE: 1.8},
        hours=((18, 22, 1.6), (22, 5, 1.3)),
    ),
    active=1.4,  # it asks for nothing: welcome while the user types
    fast=False,
    activity=True,
)
VICTORY_LEAP = _record(
    "fold_victory_leap",
    (3.5, 4.1),
    0.3,
    1200.0,
    fit=Fit(watching=_OUT, hours=((22, 7, _OUT),)),
    requires=_NOT_TYPING,
    trait="energy",
    leaps=True,
)
FAST_ASLEEP = _record(
    "fold_fast_asleep",
    (28.0, 45.0),
    1.2,
    900.0,
    fit=Fit(watching=1.5, hours=((22, 5, 5.0), (5, 12, _OUT), (12, 22, 0.5))),
    active=0.5,
    idle=1.8,
    settled=45.0,
    trait="sleepiness",
    fast=False,
    activity=True,
)

ACTIVITIES: tuple[Activity, ...] = (
    Activity(1, "Hello there", play.hello, HELLO, 0.43),
    Activity(2, "All ears", play.all_ears, ALL_EARS, 0.4),
    Activity(3, "Double take"),
    Activity(4, "Shy peek"),
    Activity(5, "Yes, yes"),
    Activity(6, "Nope"),
    Activity(7, "Happy hops", play.happy_hops, HAPPY_HOPS, 0.2),
    Activity(8, "The giggles", play.giggles, GIGGLES, 0.3),
    Activity(9, "Oh!"),
    Activity(10, "A little shy"),
    Activity(11, "Not so sure"),
    Activity(12, "Big heart"),
    Activity(13, "Page turn", play.page_turn, PAGE_TURN, 0.5),
    Activity(14, "Pencil notes"),
    Activity(15, "Typing away"),
    Activity(16, "Aha!"),
    Activity(17, "Tea break"),
    Activity(18, "One more idea"),
    Activity(19, "Tiptoe"),
    Activity(20, "Skip along"),
    Activity(21, "Ball bounce"),
    Activity(22, "Side shuffle"),
    Activity(23, "Balancing act"),
    Activity(24, "Victory leap", play.victory_leap, VICTORY_LEAP, 0.29),
    Activity(25, "Time check"),
    Activity(26, "A gentle tap"),
    Activity(27, "Stretch with me"),
    Activity(28, "Water break"),
    Activity(29, "Look over here"),
    Activity(30, "Quiet, please"),
    Activity(31, "Headphones"),
    Activity(32, "Paper plane"),
    Activity(33, "Plant care"),
    Activity(34, "Big yawn"),
    Activity(35, "Nodding off"),
    Activity(36, "Fast asleep", play.fast_asleep, FAST_ASLEEP, 0.55),
)


def implemented() -> tuple[Activity, ...]:
    return tuple(a for a in ACTIVITIES if a.score is not None)


# What the director may choose from while FOLD is on screen. Breathing is its
# calm fallback, the arrival and the exploration are shared with every skin;
# her blinks and small gestures are in ``life``.
FOLD_CATALOGUE: tuple[AmbientBehaviour, ...] = (
    BY_ID["breathe"],
    BY_ID["arrive"],
    # On legs it takes longer to get anywhere, and she stops to look about.
    replace(BY_ID["explore"], duration=(18.0, 52.0)),
    *(a.record for a in ACTIVITIES if a.record is not None),
)


def catalogue_for(skin: Skin) -> tuple[AmbientBehaviour, ...]:
    """What the character can do by herself when she looks like ``skin``."""
    return FOLD_CATALOGUE if skin.rig == "fold" else CATALOGUE


# clip id -> (performance, key moment)
SCORES: dict[str, tuple[Score, float]] = {
    a.id: (a.score, a.key) for a in ACTIVITIES if a.score is not None
}
SCORES["arrive"] = (play.glad_hop, 0.4)
