"""Scripted acceptance sessions for proactive engagement (Milestone 1.1).

A headless simulator on a fake clock: no real time, no camera, no network,
no window. It drives the real wiring: ``StateController`` with its app
tracker, working memory, human-state engine and ``BehaviourPolicy``; the real
``CharacterModel`` and ``StateReactions`` (which revalidate a request, show
it and report ACCEPTED, DISPLAYED and how it ended); and the real
``SpeechController`` with the real ``LineChooser`` and catalogue, so a
bubble's words, its replies, the answer, a close and a timeout reach the
policy through the same calls, in the same order, as in the app. Only the
three things that draw are stand-ins (the overlay window, the renderer and
the bubble widget), and the handful of app-level handlers (a click on her,
quiet mode, "Not in this app", a withdrawn offer, an app switch) are repeated
here from ``moyena.app``. Nothing of the policy's gate, pacing or break-point
logic is stubbed.

The scripted user is a timeline: which app is in front (invented apps, each
with a category from the app-category table), how the hands move, clicks on
her, what becomes of each of her bubbles, quiet mode, a locked screen.

The input model (seeded, so a run can be replayed). A typist does not pause
when it is convenient. ``Typist`` makes a timeline of single inputs: runs of
keystrokes and pointer moves 0.05 to 1.9 s apart (so the idle time read once
a second stays under 2 s for the whole run), each run followed by a gap: a
short one of a few seconds, or now and then a longer look away.

    steady   runs of 15 to 120 s; then 2 to 8 s, or (1 in 8) 10 to 45 s away
    heavy    runs of 3 to 15 min; then 2 to 6 s, or (1 in 20) 8 to 20 s away
    reading  2 to 15 s of input; then 20 to 90 s without any

A bubble the user answers or closes stops the typing from about a second
after it appears until the click, which is itself an input; one that is
ignored changes nothing. The scripted user is attentive unless a session
says otherwise: every bubble of hers that asks something is answered, with
one of its ordinary answers, never a way out or a "remind me". (Two bubbles
in a row left unanswered stretch her pacing 2.25 times by design, which by
itself makes a silence of over 20 minutes.) Session g ignores every bubble;
the extra session ``mixed-replies`` answers 70%, ignores 20% and closes 10%
with a click on the words. A conversation the user opened is always answered.
The extra session ``later`` is session a with a click at 33 minutes that is
answered "Ask me in a bit" when the conversation offers it: the follow-up
comes ten minutes later, is not one of her proactive conversations, and
must not quieten the rest of the hour (``Run.quiet`` counts it as a bubble
of hers, which is what the user sees).

For each session and seed the report gives her proactive conversations (the
unsolicited bubbles that were shown) by class and topic, when they were
shown and the gaps between them, the longest silence once the startup hold
is over, what the policy's own counters say (``policy.engagement.summary()``:
opportunities detected and missed, and the reasons bubbles were held back)
and the violations an independent look at the screen and the script finds.

The hour and its end. The session break offer is due at 60:00 and is one of
her proactive bubbles, and for about seven minutes before it the policy
holds context bubbles back so that the offer is not gated. A session that
stopped at 59:59 would never see the offer and would count that look-ahead
as silence to the end. So the sessions measured for silence (a, c and e) run
62 minutes: the offer ends the silence, like any bubble of hers. "Per hour"
is still the first sixty minutes (``Run.hour``); what came after is listed
apart.

The violations:

* a bubble started in a protected context (a meeting, quiet or private app
  in front, quiet mode, Don't disturb, a locked screen), or left up when
  quiet mode was turned on;
* under the mode's minimum gap, or over its cap in a rolling hour;
* two bubbles on screen at once, or hers over a conversation;
* her bubble inside the wait after a conversation the user opened, or
  inside the spacing after another kind of bubble of her own;
* a moment said in the middle of typing: idle under the mode's gentle idle
  and not at a strict break point;
* the same companion topic twice in a row;
* an app's name or bundle id, or a line she said, in the engagement
  counters, their log line or anything logged during the run;
* counters that do not add up: per kind, opportunities detected = started
  + missed + still open;
* a click on her that was refused, or counted in the mode's gate;
* a "Not now", "Not in this app" or "Don't disturb" that did not close the
  bubble at once.

Check-ins, break offers and greetings are not under the break-point rule (it
is a rule for the moments); how many of those appeared in the middle of
typing is reported as a number, not as a violation.

    uv run python scripts/simulate_engagement.py
    uv run python scripts/simulate_engagement.py --sessions a d --seeds 1 2 3 --times
    uv run python scripts/simulate_engagement.py --json sessions.json

Synthetic data only; nothing is written unless ``--json`` is given. The
output names no app: an invented app appears as its category at most.

Speed. With the camera off, nearly all of a tick is the evidence aggregator
adding up camera fields that are all zero. ``CameraOffEvidence`` adds up
only the two activity fields and hands the rest to the stock code, which
gives the same snapshots (``tests/test_engagement_sessions.py`` compares
them); ``--exact`` runs the stock aggregator instead.
"""

from __future__ import annotations

import argparse
import heapq
import json
import logging
import math
import os
import random
import statistics
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import islice, pairwise
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF

from moyena import config as config_mod
from moyena.awareness.model import (
    MODE_LIMITS,
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    InteractionMode,
    Moment,
)
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState, CharacterStateChanged
from moyena.dialogue.catalogue import LineChooser
from moyena.dialogue.feedback import WAYS_OUT, QuietAppRequested, Reply
from moyena.perception.events import PerceptionObservation
from moyena.state.activity import ActivitySample, SleepDetector, SystemEvent, SystemEventKind
from moyena.state.engagement import COMPANION, EngagementSummary, log_class, reason_kind
from moyena.state.events import BehaviourDecided, OfferWithdrawn
from moyena.state.evidence import EvidenceAggregator, WindowEvidence, _Bucket
from moyena.state.policy import _NOT_A_HOLD, BREAKPOINT_TIERS, HOUR, MOMENT_TOPIC, WORDS_LINGER
from moyena.state.schema import (
    COMPANION_TOPICS,
    PAUSE_TOPICS,
    BehaviourDecision,
    DecisionKind,
    Topic,
)
from moyena.ui.speech import ACK_SECONDS, Showing, SpeechController
from moyena.ui.state_controller import StateController

MIN = 60.0
START = 1000.0  # the fake clock's first reading (monotonic seconds)
TODAY = date(2026, 12, 16)
DEFAULT_SEEDS: tuple[int, ...] = (1, 2, 3, 4, 5)
CLICK = "click"  # the class of a conversation the user opened

Q, B, C = InteractionMode.QUIET, InteractionMode.BALANCED, InteractionMode.COMPANION


# -- the scripted user: hands ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InputProfile:
    """How the hands move (see the module docstring). Seconds."""

    name: str
    run: tuple[float, float]  # an unbroken run of input
    short_gap: tuple[float, float]  # the gap after most runs
    away_chance: float  # of a longer look away instead
    away: tuple[float, float]
    key_mean: float = 0.3  # between two inputs of a run, on average
    key_max: float = 1.9  # and at most: a run never shows 2 s of idle


STEADY = InputProfile("steady", (15.0, 120.0), (2.0, 8.0), 0.125, (10.0, 45.0))
HEAVY = InputProfile("heavy", (180.0, 900.0), (2.0, 6.0), 0.05, (8.0, 20.0))
READING = InputProfile("reading", (2.0, 15.0), (20.0, 90.0), 1.0, (20.0, 90.0))


class Typist:
    """A seeded timeline of single inputs. ``last`` is the latest input at
    the time it was last advanced to."""

    def __init__(self, rng: random.Random, profile: InputProfile, start: float) -> None:
        self._rng = rng
        self.profile = profile
        self.last = start  # the session opens with an input
        self._next = start
        self._run_ends = start + self._run()
        self._holds: list[tuple[float, float]] = []

    def _run(self) -> float:
        low, high = self.profile.run
        # Log-uniform: short runs are the common ones.
        return float(low * math.exp(self._rng.random() * math.log(high / low)))

    def _key(self) -> float:
        p = self.profile
        return min(0.05 + self._rng.expovariate(1.0 / p.key_mean), p.key_max)

    def _gap(self) -> float:
        p = self.profile
        low, high = p.away if self._rng.random() < p.away_chance else p.short_gap
        return self._rng.uniform(low, high)

    def advance(self, now: float) -> None:
        """Play the timeline up to ``now``."""
        while self._next <= now:
            at = self._next
            if not any(since <= at < until for since, until in self._holds):
                self.last = max(self.last, at)
            if at < self._run_ends:
                self._next = at + self._key()
            else:
                self._next = at + self._gap()
                self._run_ends = self._next + self._run()
        self._holds = [hold for hold in self._holds if hold[1] > now]

    def touch(self, at: float) -> None:
        """An input outside the timeline: a click, an app switch, an unlock."""
        self.last = max(self.last, at)

    def hold(self, since: float, until: float) -> None:
        """No typing between these two (reading her bubble, a locked screen)."""
        if until > since:
            self._holds.append((since, until))


# -- the scripted user: the timeline ------------------------------------------------


def _app(key: str, name: str, category: AppCategory) -> AppIdentity:
    return AppIdentity.create(f"sim.moyena-fake.{key}", name, category)


# Invented apps. The names are made-up words, so one found in a log or a
# counter can only have come from here.
EDITOR = _app("editor", "Zorvex Kodo", AppCategory.CODE)
BROWSER = _app("browser", "Plimwick Surfa", AppCategory.BROWSER)
WRITER = _app("writer", "Quenby Pagio", AppCategory.DOCUMENTS)
MAIL = _app("mail", "Dravel Posta", AppCategory.MESSAGING)
ASSISTANT = _app("assistant", "Mivvo Helpa", AppCategory.CHAT_AI)
STUDIO = _app("studio", "Brolix Pikta", AppCategory.DESIGN)
PLAYER = _app("player", "Tunnivar Sona", AppCategory.MEDIA)
FILES = _app("files", "Okkel Shelfa", AppCategory.SYSTEM)
CALLS = _app("calls", "Vexmeet Rumo", AppCategory.MEETING)
HUSH = _app("hush", "Sorrel Kalma", AppCategory.DOCUMENTS)  # on the user's quiet list
VAULT = _app("vault", "Grubbin Ledga", AppCategory.OTHER)  # on the user's private list
ORDINARY: tuple[AppIdentity, ...] = (
    EDITOR, BROWSER, WRITER, MAIL, ASSISTANT, STUDIO, PLAYER, FILES,
)  # fmt: skip
ALL_APPS: tuple[AppIdentity, ...] = (*ORDINARY, CALLS, HUSH, VAULT)


@dataclass(frozen=True, slots=True)
class Step:
    """One scripted event, ``at`` seconds into the session."""

    at: float
    what: str  # "app", "click", "hush", "quiet", "lock"
    app: AppIdentity | None = None  # "app": the app now in front
    on: bool = False  # "quiet": quiet mode on or off
    seconds: float = 0.0  # "lock": for how long


@dataclass(frozen=True, slots=True)
class Treatment:
    """What becomes of her own bubbles that ask something: the chances that
    one is answered, ignored until it times out, or closed with a click on
    its words; and how long the click takes."""

    answer: float = 1.0
    ignore: float = 0.0
    close: float = 0.0
    react: tuple[float, float] = (2.0, 9.0)


IGNORE_ALL = Treatment(answer=0.0, ignore=1.0, close=0.0)
MIXED = Treatment(answer=0.7, ignore=0.2, close=0.1)


@dataclass(frozen=True, slots=True)
class Wish:
    """One explicit request the scripted user makes once, the first time it
    can be made ``after`` seconds into the session: a reply (when a bubble
    offers it), or quiet mode from the menu while a bubble is up."""

    name: str
    reply: Reply | None  # None: turn quiet mode on
    on: str  # "click": a conversation the user opened; "own": a bubble of hers
    after: float = 0.0
    needs: str = ""  # only once the wish of this name was made


Plan = Callable[[random.Random], list[Step]]


@dataclass(frozen=True, slots=True)
class Session:
    key: str
    title: str
    plan: Plan
    mode: InteractionMode = C
    awareness: bool = True
    minutes: float = 60.0
    profile: InputProfile = STEADY
    treatment: Treatment = field(default_factory=Treatment)
    wishes: tuple[Wish, ...] = ()
    quiet_apps: frozenset[str] = frozenset()
    private_apps: frozenset[str] = frozenset()
    # Sessions of one family share the timeline and the typing for a seed,
    # so they differ only in what the session changes (mode, treatment).
    family: str = ""
    # Parts of the hour, for the report: (name, from, to) in seconds.
    parts: tuple[tuple[str, float, float], ...] = ()


def _one_app(app: AppIdentity) -> Plan:
    return lambda _rng: [Step(0.0, "app", app=app)]


def _mixed(rng: random.Random) -> list[Step]:
    """Five to eight ordinary apps, a switch every one to six minutes."""
    apps = rng.sample(ORDINARY, rng.randint(5, 8))
    front = apps[0]
    steps = [Step(0.0, "app", app=front)]
    at = rng.uniform(1 * MIN, 6 * MIN)
    while at < 60 * MIN:
        front = rng.choice([a for a in apps if a is not front])
        steps.append(Step(at, "app", app=front))
        at += rng.uniform(1 * MIN, 6 * MIN)
    return steps


def _clicks(rng: random.Random) -> list[Step]:
    """One app; a click on her every four to six minutes."""
    steps = [Step(0.0, "app", app=EDITOR)]
    at = rng.uniform(4 * MIN, 6 * MIN)
    while at < 60 * MIN:
        steps.append(Step(at, "click"))
        at += rng.uniform(4 * MIN, 6 * MIN)
    return steps


def _protected(_rng: random.Random) -> list[Step]:
    return [
        Step(0.0, "app", app=CALLS),
        Step(15 * MIN, "app", app=HUSH),
        Step(30 * MIN, "app", app=VAULT),
        Step(40 * MIN, "quiet", on=True),  # before the switch: never unprotected
        Step(40 * MIN, "app", app=EDITOR),
        Step(50 * MIN, "quiet", on=False),
    ]


def _requests(_rng: random.Random) -> list[Step]:
    """After the switch at 24 min the whole curiosity wait runs (the app she
    was asked to be quiet in was in front until then), so the bubble that is
    answered "Not now" comes late in the hour and the next bubble of hers,
    the one quiet mode is turned on at, is the break offer at 60:00. The
    session runs to 64 minutes for it."""
    return [
        Step(0.0, "app", app=EDITOR),
        Step(12 * MIN, "hush"),  # "Keep Quiet in the Current App", from the menu
        Step(24 * MIN, "app", app=WRITER),
        Step(62 * MIN, "quiet", on=True),  # if no bubble came to turn it on at
        Step(63 * MIN, "click"),  # a click is still answered in quiet mode
    ]


def _later(_rng: random.Random) -> list[Step]:
    """One app, and a click on her at 33 minutes (answered "Ask me in a bit"
    if the conversation offers it): some minutes after a bubble of hers, so
    that the next one of her own is due before the follow-up is."""
    return [Step(0.0, "app", app=EDITOR), Step(33 * MIN, "click")]


def _lock(_rng: random.Random) -> list[Step]:
    return [Step(0.0, "app", app=EDITOR), Step(20 * MIN, "lock", seconds=8 * MIN)]


_PROTECTED_PARTS = (
    ("meeting app", 0.0, 15 * MIN),
    ("quiet app", 15 * MIN, 30 * MIN),
    ("private app", 30 * MIN, 40 * MIN),
    ("quiet mode", 40 * MIN, 50 * MIN),
    ("normal", 50 * MIN, 60 * MIN),
)

SESSIONS: dict[str, Session] = {
    s.key: s
    for s in (
        Session("a", "one app, steady ordinary work", _one_app(EDITOR), minutes=62.0, family="a"),
        Session("b", "one app, heavy concentration", _one_app(EDITOR), profile=HEAVY),
        Session("c", "mixed use: 5 to 8 apps, a switch every 1 to 6 min", _mixed, minutes=62.0),
        Session("d", "a click on her every 4 to 6 min, answered", _clicks),
        Session(
            "e", "reading and thinking pauses", _one_app(BROWSER), minutes=62.0, profile=READING
        ),
        Session(
            "f",
            "protected: meeting, quiet app, private app, quiet mode, then normal",
            _protected,
            quiet_apps=frozenset({HUSH.bundle_id}),
            private_apps=frozenset({VAULT.bundle_id}),
            parts=_PROTECTED_PARTS,
        ),
        Session(
            "f2",
            "explicit requests: quiet in this app, Not now, quiet mode",
            _requests,
            minutes=64.0,
            wishes=(
                Wish("not now", Reply.NOT_NOW, "own", after=24 * MIN),
                Wish("quiet mode", None, "own", after=24 * MIN, needs="not now"),
            ),
            parts=(
                ("before", 0.0, 12 * MIN),
                ("quiet app (asked)", 12 * MIN, 24 * MIN),
                ("other app", 24 * MIN, 64 * MIN),
            ),
        ),
        Session(
            "g", "session a, every bubble ignored", _one_app(EDITOR), treatment=IGNORE_ALL,
            family="a",
        ),
        Session("h-balanced", "session a in Balanced mode", _one_app(EDITOR), mode=B, family="a"),
        Session("h-quiet", "session a in Quiet mode", _one_app(EDITOR), mode=Q, family="a"),
        Session(
            "i", "session a with App Awareness off", _one_app(EDITOR), awareness=False, family="a"
        ),
        Session(
            "mixed-replies",
            "extra: session a, bubbles answered 70%, ignored 20%, closed 10%",
            _one_app(EDITOR),
            treatment=MIXED,
            family="a",
        ),
        Session(
            "later",
            "extra: session a, and \"Ask me in a bit\" on a click at 33 min",
            _later,
            minutes=62.0,
            wishes=(Wish("ask me in a bit", Reply.REMIND_IN_A_BIT, "click", after=30 * MIN),),
            family="a",
        ),
        Session(
            "lock",
            "extra: 20 min, the screen locked for 8 min, 32 min",
            _lock,
            parts=(("locked", 20 * MIN, 28 * MIN),),
        ),
    )
}  # fmt: skip


# -- the stage: what draws, without a window -----------------------------------------


class _Signal:
    """The little of a Qt signal the speech controller uses."""

    def __init__(self) -> None:
        self._slots: list[Callable[..., object]] = []

    def connect(self, slot: Callable[..., object]) -> None:
        self._slots.append(slot)

    def emit(self, *args: object) -> None:
        for slot in list(self._slots):
            slot(*args)


class _Reactions:
    def wind_up(self) -> None:
        return None

    def answered(self, _reply: Reply) -> None:
        return None


class _Stage:
    """The overlay window and the renderer, as far as the speech controller
    asks: a place on screen and nothing drawn."""

    window_mode = "normal"

    def __init__(self) -> None:
        self.position_changed = _Signal()
        self.reactions = _Reactions()
        self.speech_expression: object = None

    def x(self) -> int:
        return 0

    def y(self) -> int:
        return 0

    def width(self) -> int:
        return 160

    def height(self) -> int:
        return 160

    def update(self) -> None:
        return None

    def sync(self) -> None:
        return None

    def body_rect(self, width: float, height: float) -> QRectF:
        return QRectF(0.0, 0.0, width, height)

    def hit_rect(self, width: float, height: float) -> QRectF:
        return QRectF(0.0, 0.0, width, height)


class _Words:
    """The bubble widget without a window: it knows whether words are up and
    hides them after ``timeout`` on the fake clock (the widget's own timer)."""

    def __init__(self, sim: Simulation) -> None:
        self._sim = sim
        self.replied = _Signal()
        self.closed = _Signal()
        self.timed_out = _Signal()
        self.calm = False
        self.reduce_motion = False
        self.visible = False
        self._timer = 0  # each start or stop of the timer makes older ones stale

    def present(
        self,
        text: str,
        replies: Sequence[tuple[Reply, str]] = (),
        *,
        timeout: float | None = None,
        **_placing: object,
    ) -> None:
        self.visible = True
        self._timer += 1
        if timeout is not None:
            self._sim.after(max(0.001, timeout), self._time_out, self._timer)
        self._sim.words_shown(text)

    def _time_out(self, timer: int) -> None:
        if timer == self._timer and self.visible:
            self.visible = False
            self._sim.words_hidden()
            self.timed_out.emit()

    def dismiss(self) -> None:
        self._timer += 1
        if self.visible:
            self.visible = False
            self._sim.words_hidden()

    def isVisible(self) -> bool:  # noqa: N802 (the widget's name)
        return self.visible

    def follow(self, *_placing: object) -> None:
        return None

    def set_window_mode(self, _mode: str) -> None:
        return None

    def close(self) -> None:
        return None


class _FrontApps:
    """The app sensor: reads the scripted front app, only while App
    Awareness is on, and hands over a private app as ``PRIVATE_APP`` like the
    real one does."""

    def __init__(self, sim: Simulation) -> None:
        self._sim = sim
        self._settings = AwarenessSettings()
        self.reads = 0
        self.read_while_off = 0

    def set_settings(self, settings: AwarenessSettings) -> None:
        self._settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        if not self._settings.enabled:
            self.read_while_off += 1
            return None
        self.reads += 1
        app = self._sim.front
        private = {b.casefold() for b in self._settings.private_apps}
        if app is not None and app.bundle_id.casefold() in private:
            app = PRIVATE_APP
        return ForegroundObservation(at, app, source)


class _Hands:
    """The activity sensors: idle seconds from the typist, and the lock."""

    idle_available = True
    lock_available = True

    def __init__(self, sim: Simulation) -> None:
        self._sim = sim

    def sample(self) -> ActivitySample:
        sim = self._sim
        return ActivitySample(sim.clock(), sim.idle(), sim.locked)


class CameraOffEvidence(EvidenceAggregator):
    """The stock evidence aggregator for a run that never has a camera: each
    window adds up only the two activity fields (every camera field stays
    zero) and the stock code makes the same ``WindowEvidence`` of them."""

    def add_observation(self, obs: PerceptionObservation) -> None:
        raise RuntimeError("a camera observation in a run without a camera")

    def _window(self, now: float, length: int) -> WindowEvidence:
        first = math.floor(now) - length + 1
        known = active = 0.0
        # One bucket a second at most, oldest first as the stock code adds
        # them: only the last ``length`` can be in the window.
        for bucket in islice(self._buckets, max(0, len(self._buckets) - length), None):
            if bucket.second >= first:
                known += bucket.activity_known
                active += bucket.input_active
        kept = self._buckets
        self._buckets = deque((_Bucket(first, activity_known=known, input_active=active),))
        try:
            return super()._window(now, length)
        finally:
            self._buckets = kept


class _Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class _Captured(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


# -- what a run saw -------------------------------------------------------------------


@dataclass(slots=True)
class Shown:
    """One bubble as the screen had it. Times are seconds into the session."""

    request_id: int
    kind: str  # DecisionKind value
    topic: str  # Topic value
    own: bool  # unsolicited: she started it and the user had not asked for it
    requested: bool  # a follow-up or reminder the user asked for
    at: float
    replies: tuple[str, ...]
    idle: float  # seconds since the last input when it appeared
    strict: bool  # at a strict break point, by the script
    protected: tuple[str, ...]  # protected contexts in force when it appeared
    front: str  # the category of the app in front, "private" or "unknown"
    covered: int | None = None  # the request whose words were still up
    in_conversation: bool = False  # a conversation the user opened was up
    ended: float | None = None  # when the request closed
    how: str = ""  # answered, ignored, read, closed, interrupted, withdrawn
    reply: str = ""
    said: float | None = None  # when the user answered
    hidden: float | None = None  # when its words (and acknowledgement) went

    @property
    def cls(self) -> str:
        """The class it is reported under."""
        if self.kind == DecisionKind.CONVERSATION.value:
            return CLICK
        return log_class(self.topic)


@dataclass(frozen=True, slots=True)
class Violation:
    rule: str
    at: float  # seconds into the session
    detail: str

    def __str__(self) -> str:
        return f"{self.rule} at {self.at / 60:.1f} min: {self.detail}"


@dataclass(slots=True)
class Run:
    """One session with one seed: what was shown, what the counters say."""

    session: Session
    seed: int
    shown: list[Shown]
    summary: EngagementSummary
    log_line: str | None
    violations: list[Violation]
    wishes: dict[str, float]  # explicit requests made: name -> when
    clicks: int  # scripted clicks on her
    gate_count: int  # bubbles the mode's gate holds for the last hour
    sensor_reads: int
    wall_seconds: float
    # Per second of the session, the reason kinds the policy's decision gave
    # for holding a bubble back (``BehaviourDecision.suppressed``).
    held: list[tuple[str, ...]] = field(default_factory=list)
    # Opportunities neither started nor missed when the session ended, by
    # kind (``BehaviourPolicy.open_opportunities``).
    still_open: dict[str, int] = field(default_factory=dict)
    # Every reason the policy gave in the session, numbers taken out: each
    # decision's reason and what it held back, and how each request ended.
    reasons: frozenset[str] = frozenset()

    @property
    def seconds(self) -> float:
        return self.session.minutes * MIN

    @property
    def own(self) -> list[Shown]:
        """Her proactive conversations: unsolicited bubbles that were shown."""
        return [b for b in self.shown if b.own]

    @property
    def hour(self) -> list[Shown]:
        """Those of the first sixty minutes: what "per hour" counts. A
        session measured for silence runs two minutes longer (see the
        module docstring)."""
        return self.own_between(0.0, HOUR)

    @property
    def conversations(self) -> list[Shown]:
        return [b for b in self.shown if b.cls == CLICK]

    @property
    def times(self) -> list[float]:
        return [b.at for b in self.own]

    @property
    def gaps(self) -> list[float]:
        return [b - a for a, b in pairwise(self.times)]

    @property
    def by_class(self) -> dict[str, int]:
        return dict(Counter(b.cls for b in self.own))

    @property
    def by_topic(self) -> dict[str, int]:
        return dict(Counter(b.topic for b in self.own))

    @property
    def companion_topics(self) -> list[str]:
        return [b.topic for b in self.own if b.cls == COMPANION]

    @property
    def hold_ends(self) -> float:
        """When the startup hold is over: the mode's minimum gap after the start."""
        return MODE_LIMITS[self.session.mode].min_gap_seconds

    @property
    def silence(self) -> tuple[float, float]:
        """The longest stretch without a proactive bubble appearing, from
        the end of the startup hold to the end of the session: (from, to)."""
        marks = [self.hold_ends, *[t for t in self.times if t > self.hold_ends], self.seconds]
        return max(pairwise(marks), key=lambda pair: pair[1] - pair[0])

    @property
    def longest_silence(self) -> float:
        since, until = self.silence
        return until - since

    @property
    def quiet(self) -> tuple[float, float]:
        """The longest stretch in which she opened no bubble at all: like
        ``silence``, but a follow-up the user asked for ends it too. To the
        user that is a bubble of hers like any other, although it is not one
        of her proactive conversations and is not counted as one."""
        opened = [b.at for b in self.shown if b.own or b.requested]
        marks = [self.hold_ends, *[t for t in opened if t > self.hold_ends], self.seconds]
        return max(pairwise(marks), key=lambda pair: pair[1] - pair[0])

    @property
    def longest_quiet(self) -> float:
        since, until = self.quiet
        return until - since

    def held_between(self, since: float, until: float) -> Counter[str]:
        """How many decisions each reason kind held a bubble back for."""
        found: Counter[str] = Counter()
        for reasons in self.held[math.ceil(since) : math.ceil(until)]:
            found.update(reasons)
        return found

    def own_between(self, since: float, until: float) -> list[Shown]:
        return [b for b in self.own if since <= b.at < until]

    @property
    def said_mid_typing(self) -> list[Shown]:
        """Her bubbles that appeared in the middle of typing (idle under the
        mode's gentle idle, not at a strict break point). For a moment that
        is a violation; a check-in, a break offer or a greeting is not under
        the break-point rule, and those are what this lists."""
        tiers = BREAKPOINT_TIERS[self.session.mode]
        floor = tiers.gentle_idle if tiers is not None else _RUN_GAP
        return [
            b
            for b in self.own
            if b.kind != DecisionKind.CONTEXT.value and not b.strict and b.idle < floor
        ]

    def numbers(self) -> dict[str, Any]:
        """The run in numbers, for the table and ``--json``. No app, no words."""
        s = self.summary
        gaps = self.gaps
        return {
            "session": self.session.key,
            "seed": self.seed,
            "mode": self.session.mode.value,
            "minutes": self.session.minutes,
            "proactive": len(self.hour),
            "after_the_hour": [b.topic for b in self.own if b.at >= HOUR],
            "by_class": dict(sorted(self.by_class.items())),
            "by_topic": dict(sorted(self.by_topic.items())),
            "times_min": [round(t / 60, 1) for t in self.times],
            "gap_min": round(min(gaps) / 60, 1) if gaps else None,
            "gap_median": round(statistics.median(gaps) / 60, 1) if gaps else None,
            "gap_max": round(max(gaps) / 60, 1) if gaps else None,
            "longest_silence_min": round(self.longest_silence / 60, 1),
            "longest_silence_from_to_min": [round(t / 60, 1) for t in self.silence],
            "longest_quiet_min": round(self.longest_quiet / 60, 1),
            "longest_silence_held": dict(self.held_between(*self.silence).most_common()),
            "ended": dict(sorted(Counter(b.how or "still up" for b in self.own).items())),
            "clicks": self.clicks,
            "click_conversations": len(self.conversations),
            "requested_bubbles": sum(1 for b in self.shown if b.requested),
            "not_moments_mid_typing": len(self.said_mid_typing),
            "parts": {
                name: len(self.own_between(since, until))
                for name, since, until in self.session.parts
            },
            "wishes_min": {name: round(at / 60, 1) for name, at in self.wishes.items()},
            "opportunities": s.detected,
            "opportunities_by_kind": dict(s.opportunities),
            "started": dict(s.started),
            "missed": s.suppressed,
            "missed_reasons": dict(s.missed),
            "missed_kinds": dict(s.missed_kinds),
            "held_decisions": dict(s.held),
            "still_open": dict(sorted(self.still_open.items())),
            "violations": [str(v) for v in self.violations],
        }


# -- the design's strict break point, from the script alone -------------------------------
#
# Written from the design's words, not from the working memory's code:
# "continuous input in one app (idle < 5 s for 10 s or more) is never a break
# point; otherwise idle >= 15 s, or within 30 s of a switch or of input
# returning." Read once a second, as the app reads it.

_RUN_GAP = 5.0
_RUN_LONG = 10.0
_BREAK_IDLE = 15.0
_BREAK_WINDOW = 30.0
_JITTER = 0.5


class _BreakPoints:
    def __init__(self) -> None:
        self._last_input: float | None = None
        self._run_since: float | None = None
        self._returned: float | None = None
        self.switched: float | None = None

    def sample(self, now: float, idle: float) -> None:
        at = now - idle
        last = self._last_input
        if last is None:
            self._last_input = at
            self._run_since = at if idle < _RUN_GAP else None
            return
        if at <= last + _JITTER:
            return
        gap = at - last
        self._last_input = at
        if gap >= _RUN_GAP or self._run_since is None:
            self._run_since = at
        if gap >= _BREAK_IDLE:
            self._returned = now

    def forget(self) -> None:
        """A lock: nothing before it says anything about what follows."""
        self._returned = self.switched = None

    def strict(self, now: float, idle: float) -> bool:
        if idle >= _BREAK_IDLE:
            return True
        starts = [t for t in (self._run_since, self.switched) if t is not None]
        if idle < _RUN_GAP and starts and now - max(starts) >= _RUN_LONG:
            return False
        return any(
            t is not None and now - t <= _BREAK_WINDOW for t in (self.switched, self._returned)
        )


# -- one run ------------------------------------------------------------------------------

_SHOWING_STATES = frozenset(
    {
        CharacterState.GREETING,
        CharacterState.CHECKING_IN,
        CharacterState.SUGGESTING_BREAK,
        CharacterState.CONVERSING,
    }
)
_SNOOZES = frozenset({Reply.REMIND_LATER, Reply.REMIND_IN_A_BIT})
# The kind of opportunity a started bubble's topic belongs to, for the count
# "detected = started + missed + still open".
_OPPORTUNITY_OF: dict[str, str] = {
    **{topic.value: Moment.CURIOSITY.value for topic in COMPANION_TOPICS},
    **{
        topic.value: moment.value
        for moment, topic in MOMENT_TOPIC.items()
        if moment is not Moment.CURIOSITY
    },
    Topic.GREET_RETURN.value: "greet",
    Topic.GREET_RESUMED.value: "greet",
    Topic.CHECK_IN_ACTIVE.value: "check_in",
    Topic.CHECK_IN_RESUMED.value: "check_in",
    Topic.BREAK_SESSION.value: "break",
    Topic.BREAK_FATIGUE.value: "break",
}
_ENDED = {
    "answered": "answered",
    "dismissed": "closed",
    "interrupted": "interrupted",
    "cancelled": "withdrawn",
}


class Simulation:
    """One session with one seed. ``run`` plays it and returns the ``Run``."""

    reasons: set[str]  # every reason the policy gave, numbers taken out

    def __init__(self, session: Session, seed: int, *, exact: bool = False) -> None:
        self.session = session
        self.seed = seed
        family = session.family or session.key
        self.clock = _Clock(START)
        self._events: list[tuple[float, int, Callable[..., object], tuple[object, ...]]] = []
        self._order = 0
        self._choices = random.Random(f"{seed}:{session.key}:treatment")
        self.typist = Typist(random.Random(f"{seed}:{family}:typing"), session.profile, START)
        self.steps = sorted(
            session.plan(random.Random(f"{seed}:{family}:plan")), key=lambda s: s.at
        )
        self.front: AppIdentity | None = None
        self.locked = False
        self.quiet = False
        self._dnd_until = 0.0
        self._asked_quiet: set[str] = set()  # "Not in this app", by bundle id
        self._named: str | None = None  # the last app in front that is not private
        self._breaks = _BreakPoints()
        self.shown: list[Shown] = []
        self._open: Shown | None = None  # the request on screen
        self._owner: Shown | None = None  # whose words are up
        self.lines: list[str] = []  # everything she said, for the leak check
        self.violations: list[Violation] = []
        self.wishes: dict[str, float] = {}
        self._wishes = list(session.wishes)
        self.clicks = 0
        self.held: list[tuple[str, ...]] = []
        self._presenting = False  # the speech controller is putting words up

        prefs = config_mod.CompanionSettings()
        self.prefs = prefs
        self.bus = EventBus()
        self.model = CharacterModel(
            self.bus, reaction_duration=config_mod.Config().reaction_seconds, clock=self.clock
        )
        self.sensor = _FrontApps(self)
        self.state = StateController(
            self.bus,
            activity_source=_Hands(self),
            sleep_detector=SleepDetector(monotonic=self.clock, inclusive=self.clock),
            clock=self.clock,
            app_sensor=self.sensor,
            today=lambda: TODAY,
        )
        if not exact:
            self.state.engine.evidence = CameraOffEvidence()
        self.policy = self.state.policy
        # As ``MoyenaApp`` sets the policy up from the default preferences.
        self.state.set_quiet(prefs.quiet_mode)
        self.policy.set_session_reminder(prefs.break_reminder, prefs.break_reminder_minutes)
        self.policy.set_dialogue_preferences(
            frequency=prefs.check_ins,
            check_in_minutes=prefs.check_in_minutes,
            do_not_disturb_minutes=prefs.do_not_disturb_minutes,
            remind_later_minutes=prefs.remind_later_minutes,
        )
        self.bus.subscribe(CharacterStateChanged, self._on_character)  # the screen's own view
        self.reactions = StateReactions(self.bus, self.model, policy=self.policy, clock=self.clock)
        self.reactions.attach()
        stage: Any = _Stage()
        words: Any = _Words(self)
        self.words: _Words = words
        self.speech = SpeechController(
            self.bus,
            self.model,
            self.policy,
            stage,
            stage,
            chooser=LineChooser(seed=seed, today=lambda: TODAY),
            bubble=words,
            on_dismiss=self._dismiss_offer,
            areas=lambda: (),
            clock=self.clock,
        )
        self.speech.attach()
        self.reactions.on_presented = self._presented
        self.bus.subscribe(OfferWithdrawn, self._on_offer_withdrawn)
        self.bus.subscribe(QuietAppRequested, self._on_quiet_app_requested)
        self.settings = AwarenessSettings(
            enabled=session.awareness,
            mode=session.mode,
            quiet_apps=session.quiet_apps,
            private_apps=session.private_apps,
        )

    # -- time ---------------------------------------------------------------------

    @property
    def elapsed(self) -> float:
        return self.clock() - START

    def after(self, seconds: float, call: Callable[..., object], *args: object) -> None:
        self.at(self.clock() + seconds, call, *args)

    def at(self, when: float, call: Callable[..., object], *args: object) -> None:
        self._order += 1
        heapq.heappush(self._events, (when, self._order, call, args))

    def _run_until(self, until: float) -> None:
        """Everything due up to ``until``, in order: scripted events, the
        bubble's timer, and the character's deadline (the overlay's timer)."""
        while True:
            event = self._events[0][0] if self._events else math.inf
            deadline = self.model.next_deadline()
            due = min(event, math.inf if deadline is None else deadline)
            if due > until:
                return
            self.clock.now = max(self.clock.now, due)
            if event <= due:
                _when, _order, call, args = heapq.heappop(self._events)
                call(*args)
            else:
                self.model.update()

    def idle(self) -> float:
        return max(0.0, self.clock() - self.typist.last)

    # -- the run ------------------------------------------------------------------

    def run(self) -> Run:
        started = time.perf_counter()
        self.reasons = set()
        captured = _Captured()
        logger = logging.getLogger("moyena")
        level = logger.level
        logger.addHandler(captured)
        logger.setLevel(logging.DEBUG)
        try:
            self._play()
        finally:
            logger.removeHandler(captured)
            logger.setLevel(level)
        summary = self.state.engagement.summary()
        log_line = self.state.engagement.log_line()
        self._audit(summary, log_line, captured.lines)
        now = self.clock()
        return Run(
            session=self.session,
            seed=self.seed,
            shown=self.shown,
            summary=summary,
            log_line=log_line,
            violations=sorted(self.violations, key=lambda v: v.at),
            wishes=self.wishes,
            clicks=self.clicks,
            gate_count=len(self.policy.pacing(now, now).shown),
            sensor_reads=self.sensor.reads,
            wall_seconds=time.perf_counter() - started,
            held=self.held,
            still_open=self.policy.open_opportunities(),
            reasons=frozenset(
                self.reasons | {reason_kind(entry.detail) for entry in self.policy.interactions.log}
            ),
        )

    def _play(self) -> None:
        first = [s for s in self.steps if s.at <= 0.0]
        for step in first:
            self._do(step, opening=True)
        for step in self.steps[len(first) :]:
            self.at(START + step.at, self._do, step)
        # As ``MoyenaApp`` and ``StateController.start`` do it: the settings,
        # the start of the app, the first tick.
        self.state.set_awareness(self.settings)
        self.state.engine.on_system(SystemEvent(SystemEventKind.APP_STARTED, self.clock()))
        self._tick()
        for second in range(1, round(self.session.minutes * MIN)):
            now = START + second
            self._run_until(now)
            self.clock.now = now
            self._tick()

    def _tick(self) -> None:
        now = self.clock()
        self.typist.advance(now)
        self._breaks.sample(now, self.idle())
        self.state.tick()
        last = self.state.last
        suppressed = last.decision.suppressed if last is not None else ()
        if last is not None:
            self.reasons.add(reason_kind(last.decision.reason))
            self.reasons.update(reason_kind(reason) for reason in suppressed)
        # As the policy counts them: a note that is not a hold is left out.
        self.held.append(
            tuple(
                reason_kind(reason)
                for reason in suppressed
                if not any(mark in reason for mark in _NOT_A_HOLD)
            )
        )

    # -- scripted events ----------------------------------------------------------

    def _do(self, step: Step, *, opening: bool = False) -> None:
        now = self.clock()
        if step.what == "app":
            self._switch(step.app, opening=opening)
        elif step.what == "click":
            self._click()
        elif step.what == "hush":
            self._hush()
        elif step.what == "quiet":
            self._set_quiet(step.on)
        elif step.what == "lock":
            self.locked = True
            self._breaks.forget()
            self._named = None
            self.typist.hold(now, now + step.seconds)
            self.after(step.seconds, self._unlock)

    def _hush(self) -> None:
        """ "Keep Quiet in the Current App", from the menu: she is quiet in the
        app in front from now on, as after the reply "Not in this app"."""
        if self.front is None:
            return
        self.typist.touch(self.clock())
        self.bus.publish(QuietAppRequested(self.front))
        self._asked_quiet.add(self.front.bundle_id)
        self.wishes["quiet in this app"] = self.elapsed

    def _unlock(self) -> None:
        self.locked = False
        self.typist.touch(self.clock())

    def _switch(self, app: AppIdentity | None, *, opening: bool) -> None:
        """Another app comes to the front (``MoyenaApp._on_switched``)."""
        now = self.clock()
        self.front = app
        private = app is not None and app.bundle_id in self.session.private_apps
        if app is not None and not private:
            # A switch, as the design counts one: between two apps that may
            # be known, a private one in between skipped over.
            if self._named is not None and self._named != app.bundle_id:
                self._breaks.switched = now
            self._named = app.bundle_id
        if not opening:
            self.typist.touch(now)  # the hand that switched
            self.state.on_app_switched()

    def _click(self) -> None:
        """A click on her (``MoyenaApp._on_click``)."""
        now = self.clock()
        self.clicks += 1
        self.typist.touch(now)
        decision = self.policy.start_conversation(now)
        if decision is not None:
            self.bus.publish(BehaviourDecided(decision))
            if self._open is None or self._open.request_id != decision.request_id:
                self._violate("click refused", "the conversation was not shown")
        elif self.policy.in_conversation(now):
            pass  # the conversation on screen is the one
        else:
            self.model.click()
            self._violate("click refused", "no conversation for a click")

    def _set_quiet(self, on: bool) -> None:
        """Quiet mode from the menu (``MoyenaApp.toggle_quiet``)."""
        if on == self.quiet:
            return
        self.quiet = on
        self.state.set_quiet(on)
        if on:
            self.model.withdraw_suggestion()
            self.speech.hide("quiet mode")
            if self.words.visible or self._open is not None:
                self._violate("left up", "a bubble stayed up when quiet mode was turned on")

    def _dismiss_offer(self) -> bool:
        """A click on the bubble's words (``MoyenaApp.dismiss_offer``)."""
        offer = self.model.state is CharacterState.SUGGESTING_BREAK
        if not self.model.dismiss_suggestion():
            return False
        if offer:
            self.state.dismiss()
        return True

    def _on_offer_withdrawn(self, _event: OfferWithdrawn) -> None:
        self.model.withdraw_suggestion()

    def _on_quiet_app_requested(self, event: QuietAppRequested) -> None:
        """ "Not in this app": the setting makes it last
        (``MoyenaApp._on_quiet_app_requested``)."""
        bundle_id = event.app.bundle_id
        if event.app.is_private or not config_mod.valid_bundle_id(bundle_id):
            return
        if bundle_id.casefold() in {b.casefold() for b in self.settings.quiet_apps}:
            return
        self.settings = replace(self.settings, quiet_apps=self.settings.quiet_apps | {bundle_id})
        self.state.set_awareness(self.settings)

    # -- the screen ---------------------------------------------------------------

    def _protected_now(self) -> tuple[str, ...]:
        """The protected contexts in force, by the script alone."""
        found: list[str] = []
        if self.locked:
            found.append("locked screen")
        if self.quiet:
            found.append("quiet mode")
        if self.clock() < self._dnd_until:
            found.append("don't disturb")
        app = self.front
        if app is not None:
            if app.bundle_id in self.session.private_apps:
                found.append("private app")
            elif app.category is AppCategory.MEETING:
                found.append("meeting app")
            elif app.bundle_id in self.session.quiet_apps or app.bundle_id in self._asked_quiet:
                found.append("quiet app")
        return tuple(found)

    def _front_kind(self) -> str:
        app = self.front
        if app is None:
            return "unknown"
        return "private" if app.bundle_id in self.session.private_apps else app.category.value

    def _presented(self, decision: BehaviourDecision) -> None:
        """``StateReactions`` has shown a request: the real speech controller
        puts its words up, and the screen notes what it sees."""
        covered = self._owner.request_id if self.words.visible and self._owner else None
        talking = self._open is not None and self._open.cls == CLICK
        self._presenting = True
        try:
            self.speech.present(decision)
        finally:
            self._presenting = False
        spoken = self.speech.spoken
        if spoken is None or decision.request_id is None or decision.topic is None:
            return
        conversation = decision.kind is DecisionKind.CONVERSATION
        requested = "the user asked for" in decision.reason
        now = self.clock()
        bubble = Shown(
            request_id=decision.request_id,
            kind=decision.kind.value,
            topic=decision.topic.value,
            own=not conversation and not requested,
            requested=requested,
            at=now - START,
            replies=tuple(r.value for r in spoken.replies),
            idle=self.idle(),
            strict=self._breaks.strict(now, self.idle()),
            protected=self._protected_now(),
            front=self._front_kind(),
            covered=covered,
            in_conversation=talking and not conversation,
        )
        self.shown.append(bubble)
        self._open = self._owner = bubble
        self._user_sees(bubble, spoken.replies)

    def words_shown(self, text: str) -> None:
        self.lines.append(text)

    def words_hidden(self) -> None:
        owner = self._owner
        if owner is not None and not self._presenting:
            owner.hidden = self.elapsed

    def _on_character(self, event: CharacterStateChanged) -> None:
        bubble = self._open
        if bubble is None or event.previous not in _SHOWING_STATES:
            return
        if event.current is event.previous:
            return
        bubble.ended = self.elapsed
        cause = event.cause.value
        if cause == "completed":
            asked = bubble.replies and bubble.kind != DecisionKind.GREET.value
            bubble.how = "ignored" if asked else "read"
        else:
            bubble.how = _ENDED.get(cause, cause)
        self._open = None

    # -- the user's answer to a bubble -----------------------------------------------

    def _user_sees(self, bubble: Shown, replies: tuple[Reply, ...]) -> None:
        own = bubble.cls != CLICK
        for wish in self._wishes:
            if wish.on != ("own" if own else "click") or self.elapsed < wish.after:
                continue
            if wish.needs and wish.needs not in self.wishes:
                continue
            if wish.reply is None:
                self._wishes.remove(wish)
                self.after(2.0, self._wish_quiet, wish)
                return
            if wish.reply in replies:
                self._wishes.remove(wish)
                self._answer_in(self._choices.uniform(2.0, 6.0), bubble, wish.reply, wish)
                return
        ordinary = [r for r in replies if r not in WAYS_OUT and r not in _SNOOZES]
        if not ordinary:
            return  # nothing to answer: it is read and goes by itself
        if not own:
            self._answer_in(self._choices.uniform(2.0, 6.0), bubble, self._choices.choice(ordinary))
            return
        t = self.session.treatment
        roll = self._choices.random() * (t.answer + t.ignore + t.close)
        delay = self._choices.uniform(*t.react)
        if roll < t.answer:
            self._answer_in(delay, bubble, self._choices.choice(ordinary))
        elif roll < t.answer + t.close:
            self.typist.hold(self.clock() + min(1.0, delay / 2), self.clock() + delay)
            self.after(delay, self._close, bubble)

    def _answer_in(
        self, delay: float, bubble: Shown, reply: Reply, wish: Wish | None = None
    ) -> None:
        self.typist.hold(self.clock() + min(1.0, delay / 2), self.clock() + delay)
        self.after(delay, self._answer, bubble, reply, wish)

    def _up(self, bubble: Shown) -> bool:
        spoken = self.speech.spoken
        return (
            spoken is not None
            and spoken.showing is Showing.OFFER
            and spoken.request_id == bubble.request_id
        )

    def _answer(self, bubble: Shown, reply: Reply, wish: Wish | None) -> None:
        if not self._up(bubble):
            return
        now = self.clock()
        self.typist.touch(now)
        front = self.front
        self.words.replied.emit(reply)
        if bubble.how != "answered":
            return
        bubble.reply = reply.value
        bubble.said = self.elapsed
        # What the user has now asked for, kept by the script for the audit.
        if reply is Reply.DONT_DISTURB:
            self._dnd_until = now + self.prefs.do_not_disturb_minutes * MIN
        elif reply is Reply.QUIET_HERE and front is not None:
            self._asked_quiet.add(front.bundle_id)
        if wish is not None:
            self.wishes[wish.name] = self.elapsed

    def _close(self, bubble: Shown) -> None:
        if self._up(bubble):
            self.typist.touch(self.clock())
            self.words.closed.emit()

    def _wish_quiet(self, wish: Wish) -> None:
        self.typist.touch(self.clock())
        self._set_quiet(True)
        self.wishes[wish.name] = self.elapsed

    # -- the audit ----------------------------------------------------------------

    def _violate(self, rule: str, detail: str, at: float | None = None) -> None:
        self.violations.append(Violation(rule, self.elapsed if at is None else at, detail))

    def _audit(self, summary: EngagementSummary, log_line: str | None, logged: list[str]) -> None:
        """What the screen and the script say against the rules. Works from
        ``Shown`` records and the script; the policy is asked only for its
        settings."""
        own = [b for b in self.shown if b.own]
        self._audit_screen()
        self._audit_pacing(own)
        self._audit_moments(own)
        self._audit_counts(summary, own)
        self._audit_leaks(summary, log_line, logged)

    def _audit_screen(self) -> None:
        """Nothing in a protected context, one bubble at a time, and a way
        out closes the bubble at once."""
        for b in self.shown:
            if b.cls == CLICK:
                continue
            if b.protected:
                self._violate("protected", f"{b.cls} bubble with {', '.join(b.protected)}", b.at)
            if b.covered is not None:
                self._violate("overlap", f"{b.cls} bubble over another one's words", b.at)
            if b.in_conversation:
                self._violate("overlap", f"{b.cls} bubble over a conversation", b.at)
        for b in self.conversations_shown():
            if b.covered is not None:
                over = next((x for x in self.shown if x.request_id == b.covered), None)
                if over is not None and over.ended is None:
                    self._violate("overlap", "a conversation over an open bubble", b.at)
        ways_out = {r.value for r in WAYS_OUT}
        for b in self.shown:
            if b.reply not in ways_out:
                continue
            gone = b.hidden if b.hidden is not None else self.elapsed
            if b.ended is None or b.said is None or b.ended - b.said > _JITTER:
                self._violate("not silenced", "the bubble stayed open after a way out", b.at)
            elif gone - b.said > ACK_SECONDS + _JITTER:
                self._violate("not silenced", "her words stayed up after a way out", b.at)

    def _audit_pacing(self, own: list[Shown]) -> None:
        """The mode's minimum gap and rolling-hour cap, the wait after a
        conversation and the spacing between two kinds of bubble."""
        config = self.policy.config
        limits = MODE_LIMITS[self.session.mode]
        for a, b in pairwise(own):
            if b.at - a.at < limits.min_gap_seconds:
                self._violate("min gap", f"{b.at - a.at:.0f} s after the one before", b.at)
        for i, b in enumerate(own):
            in_hour = [x for x in own[: i + 1] if b.at - x.at < HOUR]
            if len(in_hour) > limits.max_per_hour:
                self._violate("hour cap", f"{len(in_hour)} in a rolling hour", b.at)
        for i, b in enumerate(self.shown):
            if b.cls == CLICK or i == 0:
                continue
            before = self.shown[i - 1]
            if before.ended is None:
                continue
            since = b.at - before.ended
            if before.cls == CLICK:
                wait = config.after_conversation_gap + WORDS_LINGER
                if since < wait:
                    self._violate(
                        "after conversation", f"{since:.0f} s after a conversation closed", b.at
                    )
            elif before.kind != b.kind and since < config.bubble_gap + WORDS_LINGER:
                self._violate(
                    "between kinds", f"{since:.0f} s after another kind of bubble closed", b.at
                )

    def _audit_moments(self, own: list[Shown]) -> None:
        """No moment in the middle of typing, no companion topic twice running."""
        tiers = BREAKPOINT_TIERS[self.session.mode]
        pauses = {t.value for t in PAUSE_TOPICS}
        for b in own:
            if b.kind != DecisionKind.CONTEXT.value or b.topic in pauses or b.strict:
                continue
            if tiers is None or b.idle < tiers.gentle_idle:
                self._violate("mid keystroke", f"{b.cls} bubble with idle {b.idle:.1f} s", b.at)
        companions = [b for b in own if b.topic in {t.value for t in COMPANION_TOPICS}]
        for a, b in pairwise(companions):
            if a.topic == b.topic:
                self._violate("topic repeated", f"{b.topic} twice in a row", b.at)

    def _audit_counts(self, summary: EngagementSummary, own: list[Shown]) -> None:
        """The policy's counters and its gate agree with the screen (a click
        is in neither), and the front app was read only with consent."""
        if summary.initiated != len(own):
            self._violate(
                "counters",
                f"the counters say {summary.initiated} started, the screen saw {len(own)}",
                self.elapsed,
            )
        # Per kind: detected = started + missed + still open.
        started: Counter[str] = Counter()
        for topic, n in summary.started:
            started[_OPPORTUNITY_OF.get(topic, topic)] += n
        detected, missed = dict(summary.opportunities), dict(summary.missed_kinds)
        still_open = self.policy.open_opportunities()
        for kind in sorted({*detected, *missed, *started, *still_open}):
            total = started[kind] + missed.get(kind, 0) + still_open.get(kind, 0)
            if detected.get(kind, 0) != total:
                self._violate(
                    "counters",
                    f"{log_class(kind)}: {detected.get(kind, 0)} detected, but {started[kind]} "
                    f"started + {missed.get(kind, 0)} missed + {still_open.get(kind, 0)} open",
                    self.elapsed,
                )
        now = self.clock()
        gate = len(self.policy.pacing(now, now).shown)
        seen = sum(1 for b in own if self.elapsed - b.at < HOUR)
        if gate != seen:
            self._violate(
                "gate count", f"the gate holds {gate}, {seen} unsolicited shown", self.elapsed
            )
        if self.sensor.read_while_off or (not self.session.awareness and self.sensor.reads):
            self._violate("privacy", "the front app was read with App Awareness off", 0.0)

    def conversations_shown(self) -> list[Shown]:
        return [b for b in self.shown if b.cls == CLICK]

    def _audit_leaks(
        self, summary: EngagementSummary, log_line: str | None, logged: list[str]
    ) -> None:
        """No app and no line she said in the counters or the log."""
        needles = {app.bundle_id.casefold() for app in ALL_APPS}
        needles |= {app.display_name.casefold() for app in ALL_APPS}
        needles |= {line.casefold() for line in self.lines}
        places = {
            "the engagement summary": repr(summary),
            "the engagement counters": repr(vars_of(self.state.engagement)),
            "the engagement log line": log_line or "",
            "the log": "\n".join(logged),
        }
        for place, text in places.items():
            low = text.casefold()
            if any(needle in low for needle in needles if needle):
                self._violate("privacy", f"an app or a spoken line in {place}", self.elapsed)


def vars_of(obj: object) -> dict[str, object]:
    """Every attribute of ``obj``, slots included (for the leak check)."""
    found: dict[str, object] = dict(getattr(obj, "__dict__", {}))
    for name in getattr(type(obj), "__slots__", ()):
        found[name] = getattr(obj, name, None)
    return found


def simulate(session: Session | str, seed: int, *, exact: bool = False) -> Run:
    chosen = SESSIONS[session] if isinstance(session, str) else session
    return Simulation(chosen, seed, exact=exact).run()


# -- the report ---------------------------------------------------------------------------


def _spread(values: Iterable[float], digits: int = 0) -> str:
    """ "5 (4-6)": the median over the seeds and the range."""
    found = list(values)
    if not found:
        return "-"
    low, mid, high = min(found), statistics.median(found), max(found)
    if low == high:
        return f"{mid:.{digits}f}"
    return f"{mid:.{digits}f} ({low:.{digits}f}-{high:.{digits}f})"


def _total(counts: Iterable[dict[str, int]]) -> Counter[str]:
    total: Counter[str] = Counter()
    for one in counts:
        total.update(one)
    return total


def _listed(counts: Counter[str], most: int = 8) -> str:
    return "; ".join(f"{name} {n}" for name, n in counts.most_common(most)) or "none"


def print_table(
    runs: Sequence[Run], out: Callable[[str], None] = print, *, times: bool = False
) -> None:
    """A plain table, one row per session (the median over the seeds and
    the range), then each session's classes, counters and violations."""
    by_session: dict[str, list[Run]] = {}
    for run in runs:
        by_session.setdefault(run.session.key, []).append(run)
    seeds = sorted({run.seed for run in runs})
    out(f"Proactive conversations per simulated hour, seeds {seeds}: median (range)")
    out(
        f"{'session':<11} {'mode':<10} {'proactive':>10} {'gap min/med/max (min)':>24} "
        f"{'longest silence':>16} {'opps':>10} {'missed':>8} {'clicks':>7} {'violations':>10}"
    )
    for key, found in by_session.items():
        gaps = [g / 60 for run in found for g in run.gaps]
        gap = f"{min(gaps):.1f} / {statistics.median(gaps):.1f} / {max(gaps):.1f}" if gaps else "-"
        out(
            f"{key:<11} {found[0].session.mode.value:<10} "
            f"{_spread(len(r.hour) for r in found):>10} {gap:>24} "
            f"{_spread((r.longest_silence / 60 for r in found), 1):>16} "
            f"{_spread(r.summary.detected for r in found):>10} "
            f"{_spread(r.summary.suppressed for r in found):>8} "
            f"{_spread(len(r.conversations) for r in found):>7} "
            f"{sum(len(r.violations) for r in found):>10}"
        )
    for key, found in by_session.items():
        session = found[0].session
        out(f"\n[{key}] {session.title} ({session.mode.value}, {session.minutes:g} min)")
        if session.minutes * MIN > HOUR:
            late = _total(dict(Counter(b.topic for b in r.own if b.at >= HOUR)) for r in found)
            gaps_med = [statistics.median(r.gaps) / 60 for r in found if r.gaps]
            out(f"  after the hour (all seeds): {_listed(late)}")
            out(f"  median gap per seed (min): {_spread(gaps_med, 1)}")
        out(f"  by class: {_listed(_total(r.by_class for r in found))}")
        out(f"  by topic: {_listed(_total(r.by_topic for r in found), 12)}")
        ended = _total(dict(Counter(b.how or "still up" for b in r.own)) for r in found)
        out(f"  how they ended: {_listed(ended)}")
        others = sum(1 for r in found for b in r.own if b.kind != DecisionKind.CONTEXT.value)
        typing = sum(len(r.said_mid_typing) for r in found)
        out(f"  check-ins, break offers, greetings in the middle of typing: {typing} of {others}")
        if session.parts:
            parts = "; ".join(
                f"{name} {sum(len(r.own_between(a, b)) for r in found)}"
                for name, a, b in session.parts
            )
            out(f"  by part (all seeds): {parts}")
        if session.wishes:
            made = "; ".join(
                f"{w.name} {sum(1 for r in found if w.name in r.wishes)}/{len(found)}"
                for w in session.wishes
            )
            out(f"  explicit requests made (seeds): {made}")
        opps = _total(dict(r.summary.opportunities) for r in found)
        out(f"  opportunities detected: {_listed(opps)}")
        out(f"  missed, by reason: {_listed(_total(dict(r.summary.missed) for r in found))}")
        held = _total(dict(r.summary.held) for r in found)
        out(f"  held back (decisions): {_listed(held, 6)}")
        if times:
            for run in found:
                marks = " ".join(f"{b.at / 60:.1f}:{b.topic}" for b in run.own)
                out(f"  seed {run.seed}: {marks or 'none'}")
        violations = [f"seed {r.seed}: {v}" for r in found for v in r.violations]
        out(f"  VIOLATIONS: {len(violations)}")
        for line in violations[:10]:
            out(f"    {line}")


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--sessions", nargs="+", default=list(SESSIONS), choices=list(SESSIONS))
    ap.add_argument("--seeds", type=int, nargs="+", default=list(DEFAULT_SEEDS))
    ap.add_argument("--times", action="store_true", help="also print when each bubble appeared")
    ap.add_argument("--exact", action="store_true", help="the stock evidence aggregator (slow)")
    ap.add_argument("--json", type=Path, help="also write the numbers here")
    args = ap.parse_args()
    runs = [simulate(key, seed, exact=args.exact) for key in args.sessions for seed in args.seeds]
    print_table(runs, times=args.times)
    if args.json is not None:
        args.json.write_text(json.dumps([run.numbers() for run in runs], indent=1))
    return 0 if all(not run.violations for run in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
