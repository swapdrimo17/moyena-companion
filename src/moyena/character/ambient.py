"""Ambient director: plays one ambient clip after another while the character
is in Ambient mode. No Qt.

The director owns the timeline (current clip, when the next flourish is due),
the bounded history and per-behaviour start times used for cooldowns, and the
seeded random generator. It is deadline-driven like the rest of the model: it
does work only when a clip ends, when the mode changes or when the context
changes, never per frame. While the character is not on screen (hidden,
covered, paused) it is suspended and has no deadline at all.

Same seed + same calls at the same clock times = the same clips.
"""

from __future__ import annotations

import os
import random
import time
from collections import deque
from dataclasses import dataclass
from typing import NamedTuple

from moyena.character.behaviours import (
    ACTIVITY_FREQUENCIES,
    CATALOGUE,
    DEFAULT_ACTIVITY_FREQUENCY,
    DEFAULT_EXPLORE_FREQUENCY,
    DEFAULT_HOP_FREQUENCY,
    EXPLORE,
    EXPLORE_FREQUENCIES,
    FALLBACK,
    HOP_FREQUENCIES,
    PROMISE_PENDING,
    AmbientBehaviour,
    Interruption,
    explore_for,
    hop_for,
    tuned_activity,
    tuned_leap,
)
from moyena.character.personality import Personality
from moyena.character.utility import (
    MISFIT,
    TURNED_OFF,
    Context,
    Inputs,
    Selection,
    context_multiplier,
    select,
    suppression,
)

# Seconds between flourishes at the default personality. Was 20-40 s; the first
# hour of real use (Phase 4) found it not distracting, but too still.
FLOURISH_GAP = (12.0, 25.0)
REENTRY_SETTLE = 8.0  # no flourish sooner than this after returning to Ambient
MIN_BASE_CLIP = 0.25  # a breath shortened to meet a due flourish is at least this long
EVENT_SETTLE = 3.0  # seconds after an event clip before a random flourish may start
HISTORY = 32
FLOURISH_HISTORY = 8


class AmbientView(NamedTuple):
    """What the renderer needs: which behaviour, how far through, which side."""

    id: str
    progress: float
    mirrored: bool
    seconds: float = 0.0  # how long the whole clip lasts; 0 when not said


@dataclass(frozen=True, slots=True)
class Clip:
    behaviour: AmbientBehaviour
    start: float
    end: float
    mirrored: bool
    source: str  # "utility", "fallback", "preview" or "event"

    def progress(self, now: float) -> float:
        span = self.end - self.start
        return 1.0 if span <= 0 else min(max((now - self.start) / span, 0.0), 1.0)


@dataclass(frozen=True, slots=True)
class LatencyStats:
    """Selection cost, for diagnostics and benchmarks."""

    count: int = 0
    last_us: float = 0.0
    max_us: float = 0.0
    total_us: float = 0.0

    @property
    def mean_us(self) -> float:
        return self.total_us / self.count if self.count else 0.0

    def add(self, us: float) -> LatencyStats:
        return LatencyStats(self.count + 1, us, max(self.max_us, us), self.total_us + us)


@dataclass(frozen=True, slots=True)
class AmbientSnapshot:
    running: bool
    behaviour: str | None
    progress: float
    source: str | None
    history: tuple[str, ...]
    recent_flourishes: tuple[str, ...]
    selection: Selection | None
    cooldowns: dict[str, float]  # id -> seconds left
    next_flourish_in: float | None  # negative while overdue (nothing eligible yet)
    settled_for: float
    last_interruption: str
    context: Context
    personality: Personality
    seed: int
    latency: LatencyStats


class AmbientDirector:
    def __init__(
        self,
        *,
        personality: Personality | None = None,
        seed: int | None = None,
        catalogue: tuple[AmbientBehaviour, ...] = CATALOGUE,
        gap: tuple[float, float] = FLOURISH_GAP,
    ) -> None:
        if FALLBACK not in {b.id for b in catalogue}:
            raise ValueError(f"the catalogue needs the calm fallback {FALLBACK!r}")
        self.personality = personality or Personality()
        # os.urandom, not the secrets module: secrets pulls in hashlib and with
        # it OpenSSL, about 4 MB of resident memory for one random number.
        self.seed = int.from_bytes(os.urandom(4), "big") if seed is None else seed
        self._rng = random.Random(self.seed)
        self._catalogue = catalogue
        self._records = {b.id: b for b in catalogue}  # as written, before preferences
        self._by_id = dict(self._records)
        self._arrival = True
        self._disabled: frozenset[str] = frozenset()  # user preferences
        self.hop_frequency = DEFAULT_HOP_FREQUENCY
        self.activity_frequency = DEFAULT_ACTIVITY_FREQUENCY
        # Phase 5B: movement is off (stationary) until set_movement turns it on.
        self._animation_disabled: frozenset[str] = frozenset()
        self.explore_frequency: str | None = None
        self._refresh_disabled()
        self._gap = gap
        self.context = Context()
        self._in_mode = False  # the HSM is in Ambient
        self._suspended = False  # nobody can see it (hidden, covered)
        self._clip: Clip | None = None
        self._next_flourish: float | None = None
        self._settled_since = 0.0
        self._recent: deque[str] = deque(maxlen=HISTORY)
        self._recent_flourishes: deque[str] = deque(maxlen=FLOURISH_HISTORY)
        self._last_started: dict[str, float] = {}
        self._draws = 0
        self.last_selection: Selection | None = None
        self.last_interruption = ""
        self.latency = LatencyStats()

    # -- state ---------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._in_mode and not self._suspended

    @property
    def deadline(self) -> float | None:
        return self._clip.end if self.running and self._clip is not None else None

    @property
    def history(self) -> tuple[str, ...]:
        return tuple(self._recent)

    def view(self, now: float) -> AmbientView | None:
        if not self.running or self._clip is None:
            return None
        clip = self._clip
        return AmbientView(
            clip.behaviour.id, clip.progress(now), clip.mirrored, clip.end - clip.start
        )

    # -- HSM hooks -----------------------------------------------------------

    def enter(self, now: float) -> None:
        """Entry action of the Ambient mode."""
        self._set(now, in_mode=True, suspended=self._suspended, why="")

    def leave(self, now: float, why: str) -> None:
        """Exit action of the Ambient mode: a higher mode cuts the clip at once."""
        self._set(now, in_mode=False, suspended=self._suspended, why=why)

    def set_suspended(self, suspended: bool, now: float) -> bool:
        """Freeze while nobody can see the character. True if the deadline changed."""
        before = self.deadline
        self._set(now, in_mode=self._in_mode, suspended=suspended, why="hidden")
        return self.deadline != before

    def _set(self, now: float, *, in_mode: bool, suspended: bool, why: str) -> None:
        was = self.running
        self._in_mode, self._suspended = in_mode, suspended
        if was and not self.running:
            self._cut(now, why)
        elif self.running and not was:
            self._settled_since = now
            if self._next_flourish is None:
                self._next_flourish = now + self._draw_gap()
            self._next_flourish = max(self._next_flourish, now + REENTRY_SETTLE)
            self._start(self._choose(now), now)

    def _cut(self, now: float, why: str) -> None:
        clip, self._clip = self._clip, None
        if clip is not None and clip.behaviour.flourish and now < clip.end:
            self.last_interruption = (
                f"{clip.behaviour.id} cut at {clip.progress(now):.0%} by {why or 'mode change'}"
            )
            self._sooner(now)

    # -- timeline ------------------------------------------------------------

    def advance(self, now: float) -> bool:
        """Start the next clip if the current one has ended. True if one started."""
        if not self.running or self._clip is None or now < self._clip.end:
            return False
        self._start(self._choose(now), now)
        return True

    def set_context(self, context: Context, now: float) -> bool:
        """Take new context. A running flourish with the YIELD policy that the
        new context suppresses ends early. True if the clip changed."""
        old, self.context = self.context, context
        if context.quiet != old.quiet and self._next_flourish is not None:
            # Respace the pending flourish: leaving quiet mode does not burst
            # straight into a flourish.
            self._next_flourish = max(self._next_flourish, now + self._draw_gap())
        if context.promise_pending and not old.promise_pending:
            # Once per promise: the long cooldown starts over with a new one.
            for b in self._catalogue:
                if PROMISE_PENDING in b.requires:
                    self._last_started.pop(b.id, None)
        clip = self._clip
        if not self.running or clip is None:
            return False
        reason = suppression(clip.behaviour, context)
        misfit = context_multiplier(clip.behaviour, context) < MISFIT
        if reason is None and misfit and clip.behaviour.activity and clip.source != "preview":
            # The film is over, or the user is back at work: she notices.
            reason = "no longer suits the moment"
        if reason is None or clip.behaviour.interruption is not Interruption.YIELD:
            return False
        done = clip.progress(now)
        self.last_interruption = f"{clip.behaviour.id} yielded at {done:.0%}: {reason}"
        self._sooner(now)
        self._start(self._choose(now), now)
        return True

    def set_preferences(
        self,
        *,
        hop_frequency: str,
        arrival: bool,
        activity_frequency: str = DEFAULT_ACTIVITY_FREQUENCY,
    ) -> None:
        """Apply the user's animation preferences: how often to hop ("off",
        "fewer", "normal", "more"), whether to jump on app or desktop switches,
        and how often she does something of her own ("off", "now_and_then",
        "often"). A clip already running finishes as it is."""
        if hop_frequency not in HOP_FREQUENCIES:
            raise ValueError(f"unknown hop frequency {hop_frequency!r}")
        if activity_frequency not in ACTIVITY_FREQUENCIES:
            raise ValueError(f"unknown activity frequency {activity_frequency!r}")
        self.hop_frequency = hop_frequency
        self.activity_frequency = activity_frequency
        self._arrival = arrival
        disabled = set()
        for bid, record in self._records.items():
            if bid == "hop":
                self._by_id[bid] = hop_for(hop_frequency)
            elif record.leaps:
                self._by_id[bid] = tuned_leap(record, hop_frequency)
            elif record.activity:
                self._by_id[bid] = tuned_activity(record, activity_frequency)
            if HOP_FREQUENCIES[hop_frequency] is None and (bid == "hop" or record.leaps):
                disabled.add(bid)
            if ACTIVITY_FREQUENCIES[activity_frequency] is None and record.activity:
                disabled.add(bid)
        self._catalogue = tuple(self._by_id[b.id] for b in self._catalogue)
        if not arrival:
            disabled.add("arrive")
        self._animation_disabled = frozenset(disabled)
        self._refresh_disabled()

    @property
    def behaviours(self) -> tuple[str, ...]:
        """Ids of everything the character can do as it looks now."""
        return tuple(b.id for b in self._catalogue)

    def set_catalogue(self, catalogue: tuple[AmbientBehaviour, ...], now: float) -> bool:
        """What the character can do depends on who is on screen (FOLD has
        activities of her own). The user's preferences, the history and the
        cooldowns stay. True if the running clip had to give way."""
        if FALLBACK not in {b.id for b in catalogue}:
            raise ValueError(f"the catalogue needs the calm fallback {FALLBACK!r}")
        if self._records == {b.id: b for b in catalogue}:
            return False
        self._records = {b.id: b for b in catalogue}
        self._by_id, self._catalogue = dict(self._records), catalogue
        self.set_preferences(
            hop_frequency=self.hop_frequency,
            arrival=self._arrival,
            activity_frequency=self.activity_frequency,
        )
        self.set_movement(self.explore_frequency)
        clip = self._clip
        if not self.running or clip is None or clip.behaviour.id in self._by_id:
            return False
        self._cut(now, "a new appearance")
        self._start(self._choose(now), now)
        return True

    # -- Phase 5B: autonomous movement ----------------------------------------

    def set_movement(self, frequency: str | None) -> None:
        """Movement preference: None keeps the character stationary (explore is
        never chosen); "fewer", "normal" or "more" lets it explore that often.
        A clip already running finishes as it is."""
        if frequency is not None and frequency not in EXPLORE_FREQUENCIES:
            raise ValueError(f"unknown movement frequency {frequency!r}")
        self.explore_frequency = frequency
        if EXPLORE in self._by_id:
            record = explore_for(frequency or DEFAULT_EXPLORE_FREQUENCY, self._by_id[EXPLORE])
            self._catalogue = tuple(record if b.id == EXPLORE else b for b in self._catalogue)
            self._by_id[EXPLORE] = record
        self._refresh_disabled()

    def _refresh_disabled(self) -> None:
        movement_off = frozenset({EXPLORE}) if self.explore_frequency is None else frozenset()
        self._disabled = self._animation_disabled | movement_off

    # -------------------------------------------------------------------------

    @property
    def disabled(self) -> frozenset[str]:
        return self._disabled

    def preview(self, behaviour_id: str, now: float) -> bool:
        """Developer only: play ``behaviour_id`` now, ignoring utility, cooldowns,
        history, calm and quiet. Refused unless Ambient is running, so it never
        overrides a higher-priority mode. Touches nothing outside the character."""
        behaviour = self._by_id.get(behaviour_id)
        if behaviour is None or not self.running:
            return False
        self._draws += 1
        self.last_selection = Selection(
            behaviour_id, (), False, False, self.seed, self._draws - 1, 0.0, source="preview"
        )
        self._start(behaviour, now, source="preview")
        return True

    def play(self, behaviour_id: str, now: float) -> str | None:
        """Play an on-demand behaviour (the arrival after an app or desktop
        switch) now. Returns None if it started, else why it was refused.

        Unlike ``preview`` this respects the context (quiet, calm, locked
        screen) and the behaviour's cooldown. It cuts whatever ambient clip is
        running (the renderer blends out of it), because the arrival must start
        the moment the user lands on the new screen.
        """
        behaviour = self._by_id.get(behaviour_id)
        if behaviour is None or not behaviour.on_demand:
            return f"{behaviour_id!r} is not an on-demand behaviour"
        if behaviour_id in self._disabled:
            return TURNED_OFF
        if not self.running:
            return "ambient is not running"
        reason = suppression(behaviour, self.context)
        if reason is not None:
            return reason
        started = self._last_started.get(behaviour_id)
        if started is not None and now - started < behaviour.cooldown:
            return "cooldown"
        self._draws += 1
        self.last_selection = Selection(
            behaviour_id, (), False, False, self.seed, self._draws - 1, 0.0, source="event"
        )
        self._cut(now, behaviour_id)
        self._start(behaviour, now, source="event", scheduled=False)
        return None

    def _sooner(self, now: float) -> None:
        """A flourish ended early: the next one comes a gap from now, not from
        when this one would have been over."""
        if self._next_flourish is not None:
            self._next_flourish = min(self._next_flourish, now + self._draw_gap())

    def _draw_gap(self) -> float:
        lo, hi = self._gap
        return self._rng.uniform(lo, hi) * self.personality.gap_scale()

    def _choose(self, now: float) -> AmbientBehaviour:
        due_at = self._next_flourish if self._next_flourish is not None else now
        inputs = Inputs(
            personality=self.personality,
            context=self.context,
            now=now,
            flourish_due=now >= due_at,
            flourish_in=due_at - now,
            settled_for=now - self._settled_since,
            recent=self._recent,
            recent_flourishes=self._recent_flourishes,
            last_started=self._last_started,
            disabled=self._disabled,
        )
        started = time.perf_counter_ns()
        selection = select(self._catalogue, inputs, self._rng, seed=self.seed, draw=self._draws)
        self.latency = self.latency.add((time.perf_counter_ns() - started) / 1000.0)
        self._draws += 1
        self.last_selection = selection
        return self._by_id[selection.chosen]

    def _start(
        self, b: AmbientBehaviour, now: float, source: str | None = None, scheduled: bool = True
    ) -> None:
        duration = self._rng.uniform(*b.duration)
        mirrored = self._rng.random() < 0.5
        due = self._next_flourish
        if not b.flourish and due is not None and due > now:
            # End the breath when the flourish is due, so gaps stay in range.
            duration = min(duration, max(due - now, MIN_BASE_CLIP))
        if source is None:
            fallback = self.last_selection is not None and self.last_selection.fallback
            source = "fallback" if fallback else "utility"
        self._clip = Clip(b, now, now + duration, mirrored, source)
        self._recent.append(b.id)
        self._last_started[b.id] = now
        if b.flourish and scheduled:
            self._recent_flourishes.append(b.id)
            self._next_flourish = now + duration + self._draw_gap()
        elif b.flourish and self._next_flourish is not None:
            # An event clip (the arrival) leaves the flourish rhythm alone:
            # frequent app switching must not starve hops, stretches and the
            # rest. It only keeps the next one from starting on its heels.
            self._next_flourish = max(self._next_flourish, now + duration + EVENT_SETTLE)

    # -- diagnostics ---------------------------------------------------------

    def cooldowns(self, now: float) -> dict[str, float]:
        """Seconds left on each running cooldown."""
        out: dict[str, float] = {}
        for bid, started in self._last_started.items():
            if bid not in self._by_id:
                continue  # another appearance's
            left = self._by_id[bid].cooldown - (now - started)
            if left > 0:
                out[bid] = left
        return out

    def snapshot(self, now: float) -> AmbientSnapshot:
        clip = self._clip if self.running else None
        return AmbientSnapshot(
            running=self.running,
            behaviour=clip.behaviour.id if clip else None,
            progress=clip.progress(now) if clip else 0.0,
            source=clip.source if clip else None,
            history=tuple(self._recent),
            recent_flourishes=tuple(self._recent_flourishes),
            selection=self.last_selection,
            cooldowns=self.cooldowns(now),
            next_flourish_in=None if self._next_flourish is None else self._next_flourish - now,
            settled_for=now - self._settled_since if self.running else 0.0,
            last_interruption=self.last_interruption,
            context=self.context,
            personality=self.personality,
            seed=self.seed,
            latency=self.latency,
        )
