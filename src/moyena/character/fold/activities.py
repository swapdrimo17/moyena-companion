"""The register of FOLD's activities, and when each one fits. No Qt.

The 36 of the reference sheet have the number, name and group they have there;
37 is ours. To add one: write its scene (``performances`` and ``scenes_*``),
draw what it needs (``moyena.ui.fold_props``) and give it a row.

``record`` is the same ``AmbientBehaviour`` the other skins use, so the
ambient director applies the same rules to FOLD as to everyone: cooldowns,
no recent repeats, the hour, the kind of app in front, and silence in quiet
or calm mode, on a call or behind a locked screen. What she does in
between (natural idle) is not chosen by the director: ``life`` plays it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from moyena.appearance.schema import Skin
from moyena.awareness.model import AppCategory
from moyena.character.behaviours import (
    BY_ID,
    CATALOGUE,
    NO_RECENT_INPUT,
    PROMISE_PENDING,
    SCREEN_AVAILABLE,
    AmbientBehaviour,
    Fit,
    Interruption,
)
from moyena.character.fold import performances as play
from moyena.character.fold import scenes_desk as desk
from moyena.character.fold import scenes_feel as feel
from moyena.character.fold import scenes_play as games
from moyena.character.fold import scenes_talk as talk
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
_PROMISED = frozenset({SCREEN_AVAILABLE, PROMISE_PENDING})
_C = AppCategory
_OUT = 0.05  # rules a behaviour out (see ``utility.MISFIT``)
_NEVER = 0.0  # and nothing else can bring it back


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
    apart: int = 2,
) -> AmbientBehaviour:
    return AmbientBehaviour(
        behaviour_id,
        duration=seconds,
        base_weight=weight,
        cooldown=cooldown,
        curve=_breathing,
        requires=requires,
        min_settled=settled,
        not_in_last=apart,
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
    number: int  # as on the reference sheet, 1 to 36; ours come after
    name: str
    score: Score | None = None
    record: AmbientBehaviour | None = None
    key: float = 0.5  # the share of its length whose pose says it best
    kind: str = ""  # its group, for one that is not on the sheet

    @property
    def group(self) -> str:
        return self.kind or GROUPS[(self.number - 1) // 6]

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
        watching=_NEVER,  # then she watches too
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

# Two of these keep the user company and come back soon: she works while the
# user works and watches along with a film. The rest are short or rare, and
# what calls for attention or flies about waits until the hands rest.
DOUBLE_TAKE = _record(
    "fold_double_take",
    (2.6, 3.4),
    0.6,
    240.0,
    fit=Fit(watching=_NEVER),
    active=0.5,
    idle=1.0,
    trait="curiosity",
)
SHY_PEEK = _record(
    "fold_shy_peek",
    (4.6, 5.6),
    0.5,
    420.0,
    fit=Fit(watching=_NEVER),
    active=0.5,
    idle=1.0,
)
YES_YES = _record(
    "fold_yes_yes",
    (2.4, 3.0),
    0.6,
    300.0,
    fit=Fit(watching=_NEVER, categories={_C.CHAT_AI: 1.6, _C.MESSAGING: 1.5}),
    active=0.6,
    idle=1.0,
)
NOPE = _record(
    "fold_nope",
    (2.8, 3.4),
    0.35,
    600.0,
    fit=Fit(watching=_NEVER, categories={_C.CODE: 0.4, _C.GAMES: 1.5}),
    active=0.4,
    idle=1.0,
)
OH = _record(
    "fold_oh",
    (2.8, 3.6),
    0.5,
    420.0,
    fit=Fit(watching=0.8, hours=((22, 5, 0.5),)),
    active=0.4,
    idle=1.0,
    trait="curiosity",
)
A_LITTLE_SHY = _record(
    "fold_a_little_shy",
    (4.0, 5.0),
    0.45,
    600.0,
    fit=Fit(watching=_NEVER),
    active=0.4,
    idle=1.0,
    fast=False,
)
NOT_SO_SURE = _record(
    "fold_not_so_sure",
    (3.6, 4.6),
    0.5,
    420.0,
    fit=Fit(watching=_NEVER, categories={_C.CODE: 1.3, _C.CHAT_AI: 1.5}),
    active=0.6,
    idle=1.0,
    trait="curiosity",
)
BIG_HEART = _record(
    "fold_big_heart",
    (4.0, 5.0),
    0.3,
    1800.0,
    fit=Fit(watching=_NEVER, hours=((18, 22, 1.5),)),
    active=0.3,
    idle=1.0,
)
PENCIL_NOTES = _record(
    "fold_pencil_notes",
    (26.0, 40.0),
    1.3,
    700.0,
    fit=Fit(
        watching=_NEVER,
        categories={_C.DOCUMENTS: 2.5, _C.DESIGN: 3.0, _C.CHAT_AI: 1.5, _C.CODE: 0.8},
    ),
    active=1.3,
    idle=1.0,
    fast=False,
    activity=True,
)
TYPING_AWAY = _record(
    "fold_typing_away",
    (120.0, 240.0),
    3.0,
    150.0,
    fit=Fit(
        watching=_NEVER,
        long_stretch=1.5,
        categories={
            _C.CODE: 4.0,
            _C.CHAT_AI: 2.5,
            _C.DOCUMENTS: 2.0,
            _C.DESIGN: 1.5,
            _C.MESSAGING: 0.6,
            _C.MEDIA: _NEVER,
            _C.GAMES: _NEVER,
        },
        hours=((22, 5, 0.6),),
    ),
    active=1.6,
    idle=0.4,
    fast=False,
    activity=True,
    apart=3,
)
AHA = _record(
    "fold_aha",
    (3.2, 4.2),
    0.5,
    600.0,
    fit=Fit(watching=_NEVER, categories={_C.CODE: 1.4, _C.CHAT_AI: 1.6, _C.DESIGN: 1.4}),
    active=0.5,
    idle=1.0,
    trait="curiosity",
)
TEA_BREAK = _record(
    "fold_tea_break",
    (24.0, 34.0),
    1.1,
    1200.0,
    fit=Fit(
        watching=1.2,
        long_stretch=3.0,
        hours=(
            (5, 11, 1.8),
            (15, 18, 1.5),
            (22, 5, 0.6),
        ),
    ),
    active=1.0,
    idle=1.0,
    fast=False,
    activity=True,
)
ONE_MORE_IDEA = _record(
    "fold_one_more_idea",
    (4.8, 6.0),
    0.5,
    600.0,
    fit=Fit(
        watching=_NEVER,
        categories={_C.CODE: 1.3, _C.DESIGN: 1.6, _C.DOCUMENTS: 1.4},
        hours=((22, 5, 0.5),),
    ),
    active=0.5,
    idle=1.0,
)
TIPTOE = _record(
    "fold_tiptoe",
    (5.0, 8.0),
    0.5,
    900.0,
    fit=Fit(watching=_NEVER, hours=((22, 5, 1.5),)),
    active=0.3,
    idle=1.0,
    requires=_NOT_TYPING,
)
SKIP_ALONG = _record(
    "fold_skip_along",
    (4.0, 6.0),
    0.4,
    900.0,
    fit=Fit(watching=_NEVER, hours=((22, 7, _NEVER),)),
    active=0.3,
    idle=1.0,
    requires=_NOT_TYPING,
    trait="energy",
    leaps=True,
)
BALL_BOUNCE = _record(
    "fold_ball_bounce",
    (14.0, 22.0),
    0.8,
    1200.0,
    fit=Fit(
        watching=_NEVER,
        categories={_C.GAMES: 1.5},
        hours=(
            (12, 18, 1.6),
            (22, 7, _NEVER),
        ),
    ),
    active=0.3,
    idle=1.4,
    requires=_NOT_TYPING,
    trait="energy",
    activity=True,
)
SIDE_SHUFFLE = _record(
    "fold_side_shuffle",
    (4.0, 6.0),
    0.4,
    900.0,
    fit=Fit(watching=_NEVER, categories={_C.MEDIA: 1.5}, hours=((22, 7, 0.3),)),
    active=0.3,
    idle=1.0,
    requires=_NOT_TYPING,
    trait="energy",
)
BALANCING_ACT = _record(
    "fold_balancing_act",
    (8.0, 12.0),
    0.5,
    1200.0,
    fit=Fit(watching=_NEVER, hours=((22, 7, 0.3),)),
    active=0.3,
    idle=1.0,
    requires=_NOT_TYPING,
    trait="energy",
)
TIME_CHECK = _record(
    "fold_time_check",
    (6.0, 9.0),
    12.0,
    14400.0,
    fit=Fit(),
    active=1.0,
    idle=1.0,
    requires=_PROMISED,
    fast=False,
    activity=True,
)
A_GENTLE_TAP = _record(
    "fold_a_gentle_tap",
    (4.0, 5.0),
    0.25,
    3600.0,
    fit=Fit(watching=_NEVER, long_stretch=3.0, hours=((22, 7, _NEVER),)),
    active=0.3,
    idle=1.0,
    requires=_NOT_TYPING,
)
STRETCH_WITH_ME = _record(
    "fold_stretch_with_me",
    (8.0, 11.0),
    0.5,
    2700.0,
    fit=Fit(watching=_NEVER, long_stretch=5.0, hours=((22, 5, 0.4),)),
    active=0.5,
    idle=1.0,
    settled=60.0,
    trait="energy",
    fast=False,
)
WATER_BREAK = _record(
    "fold_water_break",
    (9.0, 12.0),
    0.6,
    2400.0,
    fit=Fit(
        watching=0.5,
        long_stretch=4.0,
        hours=(
            (11, 18, 1.4),
            (22, 5, 0.4),
        ),
    ),
    active=0.6,
    idle=1.0,
    fast=False,
    activity=True,
)
LOOK_OVER_HERE = _record(
    "fold_look_over_here",
    (3.2, 4.2),
    0.2,
    3600.0,
    fit=Fit(watching=_NEVER, hours=((22, 7, _NEVER),)),
    active=0.3,
    idle=1.0,
    requires=_NOT_TYPING,
)
QUIET_PLEASE = _record(
    "fold_quiet_please",
    (3.4, 4.6),
    0.4,
    1200.0,
    fit=Fit(watching=2.0, hours=((22, 5, 1.5),)),
    active=0.4,
    idle=1.0,
    fast=False,
)
HEADPHONES = _record(
    "fold_headphones",
    (30.0, 45.0),
    1.0,
    1200.0,
    fit=Fit(watching=0.5, categories={_C.MEDIA: 2.5, _C.CODE: 1.2}, hours=((22, 5, 0.8),)),
    active=1.2,
    idle=1.0,
    fast=False,
    activity=True,
)
PAPER_PLANE = _record(
    "fold_paper_plane",
    (12.0, 17.0),
    0.7,
    1500.0,
    fit=Fit(
        watching=_NEVER,
        hours=(
            (12, 18, 1.6),
            (22, 7, _NEVER),
        ),
    ),
    active=0.3,
    idle=1.4,
    requires=_NOT_TYPING,
    activity=True,
)
PLANT_CARE = _record(
    "fold_plant_care",
    (16.0, 24.0),
    0.8,
    1800.0,
    fit=Fit(
        watching=_NEVER,
        hours=(
            (5, 11, 3.0),
            (22, 5, _NEVER),
        ),
    ),
    active=0.4,
    idle=1.0,
    fast=False,
    activity=True,
)
BIG_YAWN = _record(
    "fold_big_yawn",
    (6.5, 8.5),
    0.6,
    900.0,
    fit=Fit(
        hours=(
            (22, 5, 3.0),
            (5, 8, 1.5),
            (8, 22, 0.3),
        )
    ),
    active=0.5,
    idle=1.2,
    trait="sleepiness",
    fast=False,
)
NODDING_OFF = _record(
    "fold_nodding_off",
    (20.0, 26.0),
    0.8,
    1200.0,
    fit=Fit(
        watching=1.2,
        hours=(
            (22, 5, 3.5),
            (5, 13, _NEVER),
            (13, 22, 0.4),
        ),
    ),
    active=0.3,
    idle=1.5,
    requires=_NOT_TYPING,
    settled=45.0,
    trait="sleepiness",
    fast=False,
)
WATCHING_ALONG = _record(
    "fold_watching_along",
    (180.0, 360.0),
    0.4,
    150.0,
    fit=Fit(
        watching=25.0,
        categories={
            _C.MEDIA: 2.0,
            _C.CODE: 0.3,
            _C.DOCUMENTS: 0.3,
            _C.DESIGN: 0.3,
            _C.CHAT_AI: 0.3,
        },
    ),
    active=0.6,
    idle=1.0,
    fast=False,
    activity=True,
    apart=3,
)

ACTIVITIES: tuple[Activity, ...] = (
    Activity(1, "Hello there", play.hello, HELLO, 0.43),
    Activity(2, "All ears", play.all_ears, ALL_EARS, 0.4),
    Activity(3, "Double take", talk.double_take, DOUBLE_TAKE, 0.45),
    Activity(4, "Shy peek", talk.shy_peek, SHY_PEEK, 0.45),
    Activity(5, "Yes, yes", talk.yes_yes, YES_YES, 0.45),
    Activity(6, "Nope", talk.nope, NOPE, 0.45),
    Activity(7, "Happy hops", play.happy_hops, HAPPY_HOPS, 0.2),
    Activity(8, "The giggles", play.giggles, GIGGLES, 0.3),
    Activity(9, "Oh!", feel.oh, OH, 0.3),
    Activity(10, "A little shy", feel.little_shy, A_LITTLE_SHY, 0.45),
    Activity(11, "Not so sure", feel.not_so_sure, NOT_SO_SURE, 0.45),
    Activity(12, "Big heart", feel.big_heart, BIG_HEART, 0.45),
    Activity(13, "Page turn", play.page_turn, PAGE_TURN, 0.5),
    Activity(14, "Pencil notes", desk.pencil_notes, PENCIL_NOTES, 0.45),
    Activity(15, "Typing away", desk.typing_away, TYPING_AWAY, 0.45),
    Activity(16, "Aha!", feel.aha, AHA, 0.45),
    Activity(17, "Tea break", desk.tea_break, TEA_BREAK, 0.45),
    Activity(18, "One more idea", feel.one_more_idea, ONE_MORE_IDEA, 0.45),
    Activity(19, "Tiptoe", games.tiptoe, TIPTOE, 0.45),
    Activity(20, "Skip along", games.skip_along, SKIP_ALONG, 0.45),
    Activity(21, "Ball bounce", games.ball_bounce, BALL_BOUNCE, 0.45),
    Activity(22, "Side shuffle", games.side_shuffle, SIDE_SHUFFLE, 0.45),
    Activity(23, "Balancing act", games.balancing_act, BALANCING_ACT, 0.45),
    Activity(24, "Victory leap", play.victory_leap, VICTORY_LEAP, 0.29),
    Activity(25, "Time check", talk.time_check, TIME_CHECK, 0.45),
    Activity(26, "A gentle tap", talk.gentle_tap, A_GENTLE_TAP, 0.45),
    Activity(27, "Stretch with me", feel.stretch, STRETCH_WITH_ME, 0.45),
    Activity(28, "Water break", desk.water_break, WATER_BREAK, 0.45),
    Activity(29, "Look over here", talk.look_over_here, LOOK_OVER_HERE, 0.45),
    Activity(30, "Quiet, please", talk.quiet_please, QUIET_PLEASE, 0.45),
    Activity(31, "Headphones", desk.headphones, HEADPHONES, 0.45),
    Activity(32, "Paper plane", games.paper_plane, PAPER_PLANE, 0.45),
    Activity(33, "Plant care", games.plant_care, PLANT_CARE, 0.45),
    Activity(34, "Big yawn", feel.big_yawn, BIG_YAWN, 0.45),
    Activity(35, "Nodding off", feel.nodding_off, NODDING_OFF, 0.8),
    Activity(36, "Fast asleep", play.fast_asleep, FAST_ASLEEP, 0.55),
    Activity(37, "Watching along", desk.watching_along, WATCHING_ALONG, 0.5, "At the desk"),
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
