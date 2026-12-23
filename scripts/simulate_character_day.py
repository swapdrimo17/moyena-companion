"""Full-stack simulated working day for the character, without Qt.

Drives the real ``HumanStateEngine`` + ``BehaviourPolicy`` + ``CharacterModel``
(ambient on) + ``StateReactions`` on one ``EventBus`` with a fake clock, fed by
the synthetic simulator (``moyena.state.simulation``; camera off by default,
which is the normal experience). A seeded "user" works, reads, steps away,
locks the screen, sometimes puts the computer to sleep, and now and then
clicks or drags the character, pauses or hides the app and toggles quiet mode.
Break offers and greetings get a reaction too: clicked away, dragged, ignored.

The overlay is replaced by what it does: whenever the model's deadline comes
due the clock jumps there and ``update()`` runs (one "wake-up"), and the
ambient director is suspended while the app is paused or hidden, or the
screen is locked (macOS reports that as the window not being exposed).

Reported per simulated hour: human-state and character transitions, ambient
clips and flourishes by id, the longest run of identical clips/flourishes,
gaps between flourishes, proactive requests by outcome, retries, deadline
wake-ups, and the result of continuous checks (bus subscriber counts stable,
ledger bounded, a deadline always pending when one is expected, no deadline
that fails to advance, timed states that end on time).

    uv run python scripts/simulate_character_day.py --seeds 1 2 3 --hours 8
    uv run python scripts/simulate_character_day.py --seeds 7 --hours 2 --camera
    uv run python scripts/simulate_character_day.py --mix --seeds 1 2 3

``--mix`` prints something else: what she spends her time on in five typical
moments (coding in the morning, a varied afternoon, a video in the evening,
idle late at night, a meeting), from the ambient selector alone.

Synthetic data only; nothing is written unless ``--json`` is given.
"""

from __future__ import annotations

import argparse
import heapq
import json
import math
import random
import statistics
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

from moyena.awareness.model import AppCategory
from moyena.character.behaviours import ACTIVITIES, BY_ID
from moyena.character.state import CharacterModel
from moyena.character.state_reactions import StateReactions
from moyena.character.transitions import TIMED
from moyena.character.utility import Surroundings
from moyena.core.event_bus import EventBus
from moyena.core.events import CharacterState, CharacterStateChanged, Event
from moyena.interpretation.presence import PresenceChanged, PresenceTracker
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.perception.schema import CameraState
from moyena.state.activity import ActivitySample, SystemEvent, SystemEventKind
from moyena.state.engine import HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import ActivityState, ComputerState
from moyena.state.simulation import Generator, Kind, Phase, Truth

OUTCOMES = (
    "requested",
    "accepted",
    "displayed",
    "completed",
    "interrupted",
    "dismissed",
    "rejected",
    "expired",
    "cancelled",
)
LEDGER_CAPACITY = 32  # InteractionLedger default
TIMED_SLACK = 0.5  # s a timed state may outlive its duration (deadline granularity)
STUCK_LIMIT = 3  # update() calls at one instant that leave the deadline overdue


@dataclass(frozen=True)
class UserRates:
    """Spontaneous user actions per hour while the user is at the desk."""

    click: float = 3.0
    drag: float = 1.5
    pause: float = 0.3
    hide: float = 0.2
    quiet: float = 0.25
    # Reaction to a break offer: probabilities of click (dismiss), drag, quiet on.
    offer_click: float = 0.45
    offer_drag: float = 0.10
    offer_quiet: float = 0.05
    greet_click: float = 0.25


@dataclass
class Hour:
    index: int
    human_transitions: int = 0
    character_transitions: Counter[str] = field(default_factory=Counter)
    clips: Counter[str] = field(default_factory=Counter)
    flourishes: Counter[str] = field(default_factory=Counter)
    longest_clip_run: int = 0
    longest_flourish_run: int = 0
    flourish_gaps: list[float] = field(default_factory=list)
    requests: Counter[str] = field(default_factory=Counter)  # ledger outcome totals
    issued: int = 0
    retries: int = 0
    wakeups: int = 0  # deadline-driven update() calls (the overlay's deadline timer)
    user: Counter[str] = field(default_factory=Counter)
    ambient_seconds: float = 0.0  # time the ambient director was running

    def row(self) -> dict[str, Any]:
        gaps = self.flourish_gaps
        return {
            "hour": self.index,
            "human_transitions": self.human_transitions,
            "character_transitions": sum(self.character_transitions.values()),
            "clips": sum(self.clips.values()),
            "flourishes": dict(sorted(self.flourishes.items())),
            "longest_clip_run": self.longest_clip_run,
            "longest_flourish_run": self.longest_flourish_run,
            "gap_min": round(min(gaps), 1) if gaps else None,
            "gap_median": round(statistics.median(gaps), 1) if gaps else None,
            "gap_max": round(max(gaps), 1) if gaps else None,
            "requests": {k: self.requests.get(k, 0) for k in OUTCOMES},
            "issued": self.issued,
            "retries": self.retries,
            "wakeups": self.wakeups,
            "ambient_minutes": round(self.ambient_seconds / 60, 1),
            "user": dict(sorted(self.user.items())),
        }


@dataclass
class DayReport:
    seed: int
    hours: float
    camera: bool
    per_hour: list[dict[str, Any]]
    totals: dict[str, Any]
    failures: list[str]
    character_seed: int
    wall_seconds: float


class FakeClock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


_E = TypeVar("_E", bound=Enum)


def _enum(kind: type[_E], value: str, default: _E) -> _E:
    try:
        return kind(value)
    except ValueError:
        return default


def day_phases(rng: random.Random, hours: float, camera: bool) -> list[Phase]:
    """A plausible, seeded working day: work, reading, short absences, locked
    breaks, now and then a sleeping computer (which takes no clock time)."""
    kinds = (Kind.WORK, Kind.READING, Kind.AWAY, Kind.LOCKED, Kind.SLEEP)
    weights = (0.45, 0.25, 0.12, 0.13, 0.05)
    spans = {
        Kind.WORK: (15, 70),
        Kind.READING: (5, 25),
        Kind.AWAY: (2, 12),
        Kind.LOCKED: (6, 45),
        Kind.SLEEP: (10, 60),
    }
    limit = hours * 3600.0
    phases = [Phase(Kind.WORK, min(rng.uniform(20, 40) * 60, limit), camera=camera)]
    total = phases[0].seconds
    while total < limit:
        kind = rng.choices(kinds, weights)[0]
        if kind is phases[-1].kind:
            continue
        seconds = rng.uniform(*spans[kind]) * 60
        if kind is not Kind.SLEEP:
            seconds = min(seconds, limit - total)
            total += seconds
        phases.append(Phase(kind, seconds, camera=camera))
    return phases


class DaySimulation:
    def __init__(
        self,
        seed: int,
        hours: float,
        *,
        camera: bool = False,
        policy_config: PolicyConfig | None = None,
        rates: UserRates | None = None,
        phases: list[Phase] | None = None,
    ) -> None:
        self.seed = seed
        self.hours = hours
        self.camera = camera
        self.rng = random.Random(seed)
        self.rates = rates or UserRates()
        self.phases = phases or day_phases(self.rng, hours, camera)
        self.gen = Generator(self.phases, seed=seed)
        self.start = self.gen.start
        self.clock = FakeClock(self.start)
        self.bus = EventBus()
        self.engine = HumanStateEngine(
            policy=BehaviourPolicy(policy_config), activity_available=True, lock_available=True
        )
        self.policy = self.engine.policy
        self.model = CharacterModel(self.bus, clock=self.clock, ambient=True, seed=seed)
        self.reactions = StateReactions(
            self.bus, self.model, on_change=self.sync, policy=self.policy, clock=self.clock
        )
        self.reactions.attach()
        self.tracker = PresenceTracker(self.bus)
        self.tracker.attach()
        self.bus.subscribe(PresenceChanged, lambda e: self.engine.on_camera_presence(e.current))
        self.bus.subscribe(HumanStateUpdated, self._on_human_state)
        self.bus.subscribe(CharacterStateChanged, self._on_character)
        self.bus.subscribe(BehaviourDecided, self._on_decision)
        self.handler_counts = self._handler_counts()

        self.paused = False
        self.hidden = False
        self.dragging = False
        self.present = True
        self.camera_state = CameraState.DISABLED
        self.locked = False  # a locked screen leaves the window unexposed (as on macOS)
        self._actions: list[tuple[float, int, str, float | None]] = []
        self._seq = 0
        self.failures: list[str] = []
        self.hour = Hour(0)
        self.rows: list[Hour] = []
        self._totals_at_hour: dict[str, int] = {}
        self._clip_count = 0
        self._epoch = 0  # bumps whenever ambient stops running (gaps do not span it)
        self._last_flourish: tuple[int, float] | None = None  # (epoch, end)
        self._runs = {"clip": ("", 0), "flourish": ("", 0)}
        self._run_max = Counter[str]()
        self._entered_at = self.start
        self._ambient_since: float | None = None
        self._stuck_at: float | None = None
        self._stuck = 0
        self._schedule_spontaneous()
        self.sync()

    # -- wiring helpers ------------------------------------------------------

    def _handler_counts(self) -> dict[str, int]:
        types: tuple[type[Event], ...] = (
            HumanStateUpdated,
            BehaviourDecided,
            CharacterStateChanged,
            PresenceChanged,
            CameraStateChanged,
            PerceptionObservation,
        )
        return {t.__name__: self.bus.handler_count(t) for t in types}

    def _at(self, delay: float, action: str, seconds: float | None = None) -> None:
        self._seq += 1
        heapq.heappush(self._actions, (self.clock.now + delay, self._seq, action, seconds))

    def schedule(self, offset: float, action: str, seconds: float | None = None) -> None:
        """Add a user action ``offset`` seconds after the start of the day, e.g.
        ``schedule(600, "drag", seconds=30)`` (for tests and what-if runs)."""
        self._seq += 1
        heapq.heappush(self._actions, (self.start + offset, self._seq, action, seconds))

    def _schedule_spontaneous(self) -> None:
        r = self.rates
        end = self.hours * 3600.0
        for action, per_hour in (
            ("click", r.click),
            ("drag", r.drag),
            ("pause", r.pause),
            ("hide", r.hide),
            ("quiet", r.quiet),
        ):
            t = 0.0
            while per_hour > 0:
                t += self.rng.expovariate(per_hour / 3600.0)
                if t >= end:
                    break
                self._seq += 1
                heapq.heappush(self._actions, (self.start + t, self._seq, action, None))

    @property
    def animating(self) -> bool:
        """The overlay's ``_animating and is_exposed()``."""
        return not (self.paused or self.hidden or self.locked)

    def sync(self) -> None:
        """What ``OverlayWindow.sync`` does to the model, minus the drawing."""
        self.model.set_ambient_suspended(not self.animating)
        self.model.update()
        self._observe()

    # -- observation and checks ----------------------------------------------

    def _observe(self) -> None:
        now = self.clock.now
        snap = self.model.snapshot()
        amb = snap.ambient
        assert amb is not None
        running = amb.running
        if running and self._ambient_since is None:
            self._ambient_since = now
        elif not running and self._ambient_since is not None:
            self.hour.ambient_seconds += now - self._ambient_since
            self._ambient_since = None
            self._epoch += 1
        count = amb.latency.count
        new = count - self._clip_count
        if new > 0:
            started = amb.history[-new:]
            for i, bid in enumerate(started):
                self.hour.clips[bid] += 1
                self._run("clip", bid)
                if bid in ("breathe", "blink"):
                    continue
                self.hour.flourishes[bid] += 1
                self._run("flourish", bid)
                last = self._last_flourish
                if last is not None and last[0] == self._epoch:
                    self.hour.flourish_gaps.append(now - last[1])
                current = i == len(started) - 1 and snap.deadline_in is not None
                end = now + snap.deadline_in if current and snap.deadline_in else now
                self._last_flourish = (self._epoch, end)
            self._clip_count = count
        self._check(snap.state, snap.deadline_in, running)

    def _run(self, kind: str, bid: str) -> None:
        last, n = self._runs[kind]
        n = n + 1 if bid == last else 1
        self._runs[kind] = (bid, n)
        if kind == "clip":
            self.hour.longest_clip_run = max(self.hour.longest_clip_run, n)
        else:
            self.hour.longest_flourish_run = max(self.hour.longest_flourish_run, n)
        self._run_max[kind] = max(self._run_max[kind], n)

    def _fail(self, what: str) -> None:
        if len(self.failures) < 50:
            self.failures.append(f"t+{self.clock.now - self.start:.1f}s: {what}")

    def _check(self, state: CharacterState, deadline_in: float | None, running: bool) -> None:
        if state in TIMED:
            if deadline_in is None:
                self._fail(f"{state.value} without a deadline")
        elif state is CharacterState.IDLE:
            if self.animating and (deadline_in is None or not running):
                self._fail("visible and idle, but no ambient deadline pending")
            if not self.animating and deadline_in is not None:
                self._fail("paused or hidden, but an ambient deadline is still armed")
        elif deadline_in is not None:
            self._fail(f"{state.value} has a deadline it should not have")
        if deadline_in is not None and deadline_in < -TIMED_SLACK:
            self._fail(f"deadline overdue by {-deadline_in:.2f} s in {state.value}")

    def _check_hour(self) -> None:
        counts = self._handler_counts()
        if counts != self.handler_counts:
            self._fail(f"bus subscribers changed: {self.handler_counts} -> {counts}")
        ledger = self.policy.interactions
        if len(ledger) > LEDGER_CAPACITY:
            self._fail(f"ledger holds {len(ledger)} requests (> {LEDGER_CAPACITY})")
        undelivered = ledger.undelivered()
        if len(undelivered) > 2:
            self._fail(f"{len(undelivered)} undelivered requests (> one per kind)")
        open_ = ledger.snapshot().open
        if len(open_) > 3:
            self._fail(f"{len(open_)} open requests accumulate")

    # -- event handlers -------------------------------------------------------

    def _on_human_state(self, event: HumanStateUpdated) -> None:
        """As ``MoyenaApp._on_human_state``: feed the ambient selector."""
        s = event.output.state
        computer = s.computer.state if s.computer is not None else ComputerState.UNKNOWN.value
        if self.model.set_context(
            activity=_enum(ActivityState, s.activity.state, ActivityState.UNKNOWN),
            computer=_enum(ComputerState, computer, ComputerState.UNKNOWN),
            quiet=self.policy.quiet,
        ):
            self.sync()

    def _on_decision(self, event: BehaviourDecided) -> None:
        if event.decision.attempt > 1:
            self.hour.retries += 1
        else:
            self.hour.issued += 1

    def _on_character(self, event: CharacterStateChanged) -> None:
        now = self.clock.now
        self.hour.character_transitions[f"{event.previous.value}->{event.current.value}"] += 1
        if event.previous in TIMED:
            limit = {
                CharacterState.REACTING: 1.2,
                CharacterState.GREETING: 1.6,
                CharacterState.SUGGESTING_BREAK: 45.0,
                CharacterState.CHECKING_IN: 30.0,
            }[event.previous]
            if now - self._entered_at > limit + TIMED_SLACK:
                self._fail(f"{event.previous.value} lasted {now - self._entered_at:.1f} s")
        self._entered_at = now
        if not self.present:
            return
        r, roll = self.rates, self.rng.random()
        if event.current in (CharacterState.SUGGESTING_BREAK, CharacterState.CHECKING_IN):
            if roll < r.offer_click:
                self._at(self.rng.uniform(2, 30), "click")
            elif roll < r.offer_click + r.offer_drag:
                self._at(self.rng.uniform(2, 20), "drag")
            elif roll < r.offer_click + r.offer_drag + r.offer_quiet:
                self._at(self.rng.uniform(2, 20), "quiet")
        elif event.current is CharacterState.GREETING and roll < r.greet_click:
            self._at(self.rng.uniform(0.2, 1.4), "click")

    # -- user actions (mirroring MoyenaApp) ------------------------------------

    def _act(self, action: str, seconds: float | None = None) -> None:
        if not self.present and action not in ("end_drag", "unpause", "show", "unquiet"):
            return
        self.hour.user[action] += 1
        m = self.model
        if action == "click" and not self.hidden and not self.dragging:
            self._click()
        elif action == "drag" and not self.hidden and not self.dragging:
            self.dragging = True
            m.begin_drag()
            self._at(self.rng.uniform(0.5, 5.0) if seconds is None else seconds, "end_drag")
        elif action == "end_drag" and self.dragging:
            self.dragging = False
            m.end_drag()
        elif action == "pause" and not self.paused:
            self._set_paused(True)
            self._at(self.rng.uniform(2, 20) * 60 if seconds is None else seconds, "unpause")
        elif action == "unpause" and self.paused:
            self._set_paused(False)
        elif action == "hide" and not self.hidden:
            self._set_hidden(True)
            self._at(self.rng.uniform(1, 10) * 60 if seconds is None else seconds, "show")
        elif action == "show" and self.hidden:
            self._set_hidden(False)
        elif action == "quiet" and not self.policy.quiet:
            self._toggle_quiet()
            self._at(self.rng.uniform(10, 40) * 60, "unquiet")
        elif action == "unquiet" and self.policy.quiet:
            self._toggle_quiet()
        self.sync()

    def _click(self) -> None:
        m = self.model
        offer = m.state is CharacterState.SUGGESTING_BREAK
        if m.dismiss_suggestion():
            if offer:  # as the app: closing a check-in is no "not now"
                self.policy.dismiss(self.clock.now)  # app: state.dismiss()
        else:
            m.click()

    def _toggle_quiet(self) -> None:
        quiet = not self.policy.quiet
        self.policy.set_quiet(quiet)
        if quiet:
            self.model.withdraw_suggestion()
        self.model.set_context(quiet=quiet)

    def _set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.model.set_paused(paused)
        kind = SystemEventKind.APP_PAUSED if paused else SystemEventKind.APP_RESUMED
        self.engine.on_system(SystemEvent(kind, self.clock.now))

    def _set_hidden(self, hidden: bool) -> None:
        self.hidden = hidden
        kind = SystemEventKind.APP_HIDDEN if hidden else SystemEventKind.APP_SHOWN
        self.engine.on_system(SystemEvent(kind, self.clock.now))

    # -- main loop -------------------------------------------------------------

    def advance_to(self, t: float) -> None:
        """Run every model deadline and user action due up to ``t``, in order."""
        while True:
            deadline = self.model.next_deadline()
            action_at = self._actions[0][0] if self._actions else None
            due = [x for x in (deadline, action_at) if x is not None and x <= t]
            if not due:
                break
            at = min(due)
            self.clock.now = max(self.clock.now, at)
            if action_at is not None and at == action_at and (deadline is None or deadline > at):
                _, _, action, seconds = heapq.heappop(self._actions)
                self._act(action, seconds)
                continue
            self.hour.wakeups += 1
            self.sync()
            after = self.model.next_deadline()
            if after is not None and after <= self.clock.now:
                self._stuck = self._stuck + 1 if self._stuck_at == self.clock.now else 1
                self._stuck_at = self.clock.now
                if self._stuck >= STUCK_LIMIT:
                    self._fail(f"deadline does not advance in {self.model.state.value}")
                    self.clock.now += 0.001  # step past it so the run can finish
        self.clock.now = max(self.clock.now, t)

    def _tick(self, t: float) -> None:
        last = max(0, math.ceil(self.hours) - 1)  # the closing tick belongs to the last hour
        index = min(int((t - self.start) // 3600), last)
        if index != self.hour.index:
            self._close_hour()
            self.hour = Hour(index)
        self.engine.on_camera_absence(self.tracker.absence_confirmed)
        out = self.engine.tick(t)
        self.hour.human_transitions += len(out.transitions)
        self.bus.publish(HumanStateUpdated(out))
        self._withdraw(t)
        if out.decision.proactive:
            self.bus.publish(BehaviourDecided(out.decision))

    def _withdraw(self, t: float) -> None:
        """As the app does on ``OfferWithdrawn``: the offer ends CANCELLED."""
        if self.policy.withdrawals(t) and self.model.withdraw_suggestion():
            self.sync()

    def _close_hour(self) -> None:
        if self._ambient_since is not None:
            self.hour.ambient_seconds += self.clock.now - self._ambient_since
            self._ambient_since = self.clock.now
        totals = self.policy.interactions.snapshot().totals
        for k in OUTCOMES:
            self.hour.requests[k] = totals.get(k, 0) - self._totals_at_hour.get(k, 0)
        self._totals_at_hour = dict(totals)
        self._check_hour()
        self.rows.append(self.hour)

    def run(self) -> DayReport:
        started = time.perf_counter()
        for kind, payload in self.gen:
            if kind == "truth":
                assert isinstance(payload, Truth)
                self.present = payload.present
                locked = payload.label == Kind.LOCKED.value
                if locked != self.locked:
                    self.clock.now = max(self.clock.now, payload.t)
                    self.locked = locked
                    self.sync()
            elif kind == "tick":
                assert isinstance(payload, float)
                self.advance_to(payload)
                self._tick(payload)
            elif kind == "activity":
                assert isinstance(payload, ActivitySample)
                self.advance_to(payload.timestamp)
                self.engine.on_activity(payload)
            elif kind == "system":
                assert isinstance(payload, SystemEvent)
                self.engine.on_system(payload)
            elif kind == "obs":
                assert isinstance(payload, PerceptionObservation)
                self.bus.publish(payload)
                self.engine.on_observation(payload)
                self.engine.on_camera_absence(self.tracker.absence_confirmed)
            elif kind == "camera":
                assert isinstance(payload, CameraState)
                self.bus.publish(CameraStateChanged(self.camera_state, payload))
                self.engine.on_camera_state(payload, self.clock.now)
                self.camera_state = payload
                self._withdraw(self.clock.now)
        self._close_hour()
        self.reactions.detach()
        self.tracker.detach()
        return self._report(time.perf_counter() - started)

    def _report(self, wall: float) -> DayReport:
        rows = [h.row() for h in self.rows]
        flourishes: Counter[str] = Counter()
        requests: Counter[str] = Counter()
        for h in self.rows:
            flourishes.update(h.flourishes)
            requests.update(h.requests)
        gaps = [g for h in self.rows for g in h.flourish_gaps]
        totals: dict[str, Any] = {
            "human_transitions": sum(h.human_transitions for h in self.rows),
            "character_transitions": sum(sum(h.character_transitions.values()) for h in self.rows),
            "clips": sum(sum(h.clips.values()) for h in self.rows),
            "flourishes": dict(sorted(flourishes.items())),
            "longest_clip_run": self._run_max["clip"],
            "longest_flourish_run": self._run_max["flourish"],
            "gap_min": round(min(gaps), 1) if gaps else None,
            "gap_median": round(statistics.median(gaps), 1) if gaps else None,
            "gap_max": round(max(gaps), 1) if gaps else None,
            "requests": {k: requests.get(k, 0) for k in OUTCOMES},
            "issued": sum(h.issued for h in self.rows),
            "retries": sum(h.retries for h in self.rows),
            "wakeups": sum(h.wakeups for h in self.rows),
            "ambient_hours": round(sum(h.ambient_seconds for h in self.rows) / 3600, 2),
            "ledger_size": len(self.policy.interactions),
            "ledger_ignored_acks": self.policy.interactions.ignored,
            "handlers_after_detach": self._handler_counts(),
            "phases": dict(Counter(p.kind.value for p in self.phases)),
        }
        return DayReport(
            seed=self.seed,
            hours=self.hours,
            camera=self.camera,
            per_hour=rows,
            totals=totals,
            failures=self.failures,
            character_seed=self.model.seed or 0,
            wall_seconds=round(wall, 1),
        )


def simulate(seed: int, hours: float, **kwargs: Any) -> DayReport:
    return DaySimulation(seed, hours, **kwargs).run()


# -- what she does all day: the activity mix -----------------------------------


@dataclass(frozen=True)
class Scene:
    """One stretch of a session: what the selector is told, for how long. The
    user's hands move for ``active`` seconds, then rest for ``rest``."""

    minutes: float
    surroundings: Surroundings
    active: float = 0.0
    rest: float = 0.0


def _scene(
    minutes: float, hour: int, category: AppCategory | None, active: float, rest: float, **kw: bool
) -> Scene:
    return Scene(minutes, Surroundings(category=category, hour=hour, **kw), active, rest)


_C = AppCategory
MIX_SESSIONS: dict[str, tuple[Scene, ...]] = {
    "morning coding": (
        _scene(60, 8, _C.CODE, 300, 60),
        _scene(60, 9, _C.CODE, 300, 60, long_stretch=True),
    ),
    "varied afternoon": (
        _scene(30, 13, _C.CODE, 240, 90),
        _scene(15, 13, _C.BROWSER, 60, 120),
        _scene(15, 14, _C.MESSAGING, 90, 60),
        _scene(25, 14, None, 0, 600),
        _scene(20, 14, _C.DOCUMENTS, 180, 90),
        _scene(15, 15, _C.MEDIA, 0, 600, watching=True),
    ),
    "evening video": (_scene(120, 20, _C.MEDIA, 0, 600, watching=True),),
    "late-night idle": (_scene(120, 23, None, 0, 600),),
    "meeting": (_scene(60, 11, _C.MEETING, 60, 60),),
}


@dataclass
class Mix:
    """What was played in a session: (start, end, id) of every flourish."""

    seconds: float
    played: list[tuple[float, float, str]]

    def share(self, ids: frozenset[str] | None = None) -> float:
        """Part of the time spent on ``ids`` (default: on any flourish)."""
        busy = sum(end - start for start, end, bid in self.played if ids is None or bid in ids)
        return busy / self.seconds

    @property
    def counts(self) -> Counter[str]:
        return Counter(bid for _, _, bid in self.played)

    def closest_repeat(self) -> float:
        """Shortest time between two starts of the same activity."""
        last: dict[str, float] = {}
        closest = math.inf
        for start, _, bid in self.played:
            if bid in ACTIVITIES:
                closest = min(closest, start - last.get(bid, -math.inf))
                last[bid] = start
        return closest


def activity_mix(scenes: tuple[Scene, ...], seed: int, activity_frequency: str = "often") -> Mix:
    """Play ``scenes`` to a fresh character on a fake clock."""
    clock = FakeClock(0.0)
    model = CharacterModel(EventBus(), clock=clock, ambient=True, seed=seed)
    model.set_preferences(
        hop_frequency="normal", arrival=True, activity_frequency=activity_frequency
    )
    played: list[tuple[float, float, str]] = []
    running: tuple[float, str, int] | None = None

    def observe() -> None:
        nonlocal running
        view = model.ambient
        assert view is not None
        if running is not None and running[2] == model.revision:
            return
        if running is not None and BY_ID[running[1]].flourish:
            played.append((running[0], clock.now, running[1]))
        running = (clock.now, view.id, model.revision)

    end = 0.0
    for scene in scenes:
        end += scene.minutes * 60.0
        hands = scene.active > 0
        while clock.now < end:
            model.set_context(
                activity=ActivityState.ACTIVE if hands else ActivityState.IDLE,
                computer=ComputerState.AVAILABLE,
                surroundings=scene.surroundings,
            )
            observe()
            until = min(end, clock.now + (scene.active if hands else scene.rest))
            while (deadline := model.next_deadline()) is not None and deadline < until:
                clock.now = deadline
                model.update()
                observe()
            clock.now = until
            hands = not hands and scene.active > 0
    return Mix(end, played)


def print_mix(seeds: list[int], out: Callable[[str], None] = print) -> None:
    out(
        f"{'session':<17} {'busy':>5} {'activity':>8} {'kinds':>5} {'hops':>5} "
        f"{'repeat':>7}  plays per hour"
    )
    for name, scenes in MIX_SESSIONS.items():
        mixes = [activity_mix(scenes, seed) for seed in seeds]
        n = len(mixes)
        counts = sum((m.counts for m in mixes), Counter[str]())
        hours = sum(m.seconds for m in mixes) / 3600.0
        kinds = statistics.mean(len(ACTIVITIES & m.counts.keys()) for m in mixes)
        repeat = min(m.closest_repeat() for m in mixes) / 60.0
        plays = " ".join(f"{bid} {c / hours:.1f}" for bid, c in counts.most_common())
        out(
            f"{name:<17} {sum(m.share() for m in mixes) / n:>5.0%} "
            f"{sum(m.share(ACTIVITIES) for m in mixes) / n:>8.0%} {kinds:>5.1f} "
            f"{counts['hop'] / max(counts.total(), 1):>5.0%} "
            f"{'-' if math.isinf(repeat) else f'{repeat:.0f} min':>7}  {plays or 'nothing'}"
        )


def _short(d: dict[str, int], names: dict[str, str]) -> str:
    return " ".join(f"{names.get(k, k)}{v}" for k, v in d.items() if v)


def print_report(rep: DayReport, out: Callable[[str], None] = print) -> None:
    fl = {"look_around": "L", "stretch": "S", "fidget": "F", "hop": "H", "doze": "D"}
    fl |= {bid: f" {bid} " for bid in sorted(ACTIVITIES)}
    oc = {
        "requested": "req",
        "accepted": "acc",
        "displayed": "disp",
        "completed": "done",
        "interrupted": "intr",
        "dismissed": "dism",
        "rejected": "rej",
        "expired": "exp",
        "cancelled": "canc",
    }
    out(f"\n== seed {rep.seed}: {rep.hours:g} h, camera {'on' if rep.camera else 'off'} ==")
    out(
        f"{'h':>2} {'hum':>4} {'chr':>4} {'clips':>5} {'wake':>5} {'amb min':>7} "
        f"{'flourishes':<22} {'run c/f':>7} {'gap min/med/max':>16}  requests (retries)  user"
    )
    for r in rep.per_hour:
        gaps = f"{r['gap_min']}/{r['gap_median']}/{r['gap_max']}" if r["gap_min"] else "-"
        out(
            f"{r['hour']:>2} {r['human_transitions']:>4} {r['character_transitions']:>4} "
            f"{r['clips']:>5} {r['wakeups']:>5} {r['ambient_minutes']:>7} "
            f"{_short(r['flourishes'], fl):<22} "
            f"{r['longest_clip_run']:>3}/{r['longest_flourish_run']:<3} {gaps:>16}  "
            f"{_short(r['requests'], oc)} ({r['retries']})  {_short(r['user'], {})}"
        )
    t = rep.totals
    out(f"totals: {json.dumps({k: v for k, v in t.items() if k != 'handlers_after_detach'})}")
    out(f"checks: {'PASS' if not rep.failures else 'FAIL'} ({len(rep.failures)} failures)")
    for f in rep.failures[:10]:
        out(f"  {f}")
    out(f"(simulated in {rep.wall_seconds} s wall)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--hours", type=float, default=8.0)
    ap.add_argument("--camera", action="store_true", help="simulate the camera on (default off)")
    ap.add_argument("--json", type=Path, help="also write the reports here")
    ap.add_argument("--mix", action="store_true", help="print the activity mix per moment")
    args = ap.parse_args()
    if args.mix:
        print_mix(args.seeds)
        return 0
    reports = [simulate(seed, args.hours, camera=args.camera) for seed in args.seeds]
    for rep in reports:
        print_report(rep)
    if args.json is not None:
        args.json.write_text(json.dumps([asdict(r) for r in reports], indent=1))
    return 0 if all(not r.failures for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
