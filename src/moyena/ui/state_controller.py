"""Qt side of the human-state engine: feeds it and ticks it on the UI thread.

Perception events already arrive on the UI thread through the bus, so the
engine (which is not thread-safe) is only ever touched here. A 1 s timer polls
the non-camera activity sensors (microseconds per poll), checks for sleep,
ticks the engine, and publishes ``HumanStateUpdated`` and, for proactive
decisions, ``BehaviourDecided``.

The engine runs with the camera off too: presence and activity then come from
the activity sensors, and fatigue evidence reports INSUFFICIENT.

When the camera ends (turned off, failed, isolation lost) the engine forgets
its data in that same event, and ``last`` is replaced at once by a copy
without camera data, republished so no subscriber keeps the old one. The
presence logic's ``absence_confirmed`` is passed to the engine after every
observation; an offer the policy withdraws is announced as ``OfferWithdrawn``.

Logging: only categorical text reaches the log (``out.transitions``,
``decision.reason``). Measurements stay in ``transition_details`` and
``decision.detail``, which only the diagnostics panel shows.

Milestone 1, App Awareness. The controller owns the app sensor, the app
tracker and the working memory, and feeds them on the same tick, before the
policy decides: ``tracker.sample`` with the activity sample and the date,
``memory.update`` with the tracker's ``activity`` and whether the camera sees
a face (None when the camera is off or unsure), then ``policy.set_context``
with the memory's moments and front app. The sensor is read (a poll) when
awareness turns on, which doubles as the warm-up read that keeps the first
real switch from being a cold read, right after a wake or an unlock, and
every ``APP_POLL_SECONDS`` while it is on; ``on_app_switched`` reads it on
every switch notification. While awareness is off, suspended (Moyena paused
or hidden, or "Pause App Awareness") or the screen is locked, the sensor is
never read. Turning it off, clearing it or making an app private reaches the
tracker, the memory and the policy in one call, and any bubble on screen
that may name an app is withdrawn (``OfferWithdrawn``) in that same call.
No app name or bundle id is ever logged here.

Milestone 2, the stint sink. Why reading stops decides what becomes of the
stint in progress, and the controller tells the tracker which it is. Moyena
quitting, being hidden or being paused is a suspension (``tracker.suspend``):
the stint was observed with consent, so it is ended and handed to the sink.
The user's own withdrawal (App Awareness turned off, "Pause App Awareness
for an Hour", "Clear what Moyena knows") drops it and tells the sink to
forget what is unfinished. A change to the private list reaches the tracker
whether or not anything is being read. With no sink given nothing is kept
anywhere, as in Milestone 1.

Milestone 2, persistent memory. With memory on the controller is given three
parts and is their only clock; with memory off all three are None and
nothing below happens at all.

* The port is told the time once a tick: ``time.time()`` and
  ``time.monotonic()``, read together.
* The sitting recorder gets one sample a tick, after the front app was read:
  the idle time and the lock from the activity sample, whether the Mac just
  woke, App Awareness as it is running now, the user's Activity choice
  (``set_memory_choices``), and whether a private app is in front. An app
  that could not be read counts as private: it might be one. A private or
  unreadable app seen between two samples is passed on at once
  (``private_seen``). The sample is timed on the controller's own clock, the
  one the tracker's stints are timed on, so that one ``WallAnchor`` dates
  both. Every ``SITTING_FLUSH_SECONDS`` the open sitting is sent as it stands.
* The recorder hears why reading stops, as the tracker does and right after
  it: paused, hidden and quit end the sitting and hand it over
  (``suspend``); the user's own withdrawal (App Awareness off, the pause
  hour, "Clear what Moyena knows") drops what is unfinished (``forget``).
  At quit the recorder and the port are flushed, so the last sitting is
  with memory before the app closes it.
* The recall gate becomes the policy's ``proactive_gate``: asked, on the
  controller's clock, before she starts a bubble of her own.

Memory never breaks the tick: a call that raises is counted
(``memory_faults``) and logged once, by the kind of error only.

Milestone 1.1. What the policy noticed, started and held back is counted by
the policy itself (``engagement``: kinds, reason kinds and numbers only),
shown by the diagnostics panel and logged once at quit; the controller only
tells it about a wake, so no gap between conversations spans a sleep.
"""

from __future__ import annotations

import logging
import statistics
import time
from collections import deque
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer

from moyena.awareness.apps import AppSensor, create_app_sensor
from moyena.awareness.context import WorkingMemory
from moyena.awareness.model import (
    AppActivity,
    AppCategory,
    AppIdentity,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    StintSink,
)
from moyena.awareness.tracker import AppTracker
from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, VisibilityChanged
from moyena.dialogue.feedback import FeedbackSink
from moyena.interpretation.presence import PresenceChanged
from moyena.perception.events import CameraStateChanged, PerceptionObservation
from moyena.state.activity import (
    ActivitySample,
    ActivitySource,
    SleepDetector,
    SystemEvent,
    SystemEventKind,
    create_activity_source,
)
from moyena.state.engagement import EngagementStats
from moyena.state.engine import CAMERA_OFF, EngineOutput, HumanStateEngine
from moyena.state.events import BehaviourDecided, HumanStateUpdated, OfferWithdrawn
from moyena.state.policy import MOMENT_TOPIC, BehaviourPolicy, PolicyConfig

if TYPE_CHECKING:
    from moyena.memory.activity import SittingRecorder
    from moyena.memory.contract import MemoryPort
    from moyena.memory.recall import RecallGate

log = logging.getLogger(__name__)

Clock = Callable[[], float]

APP_POLL_SECONDS = 30.0  # a reconciliation read of the front app while awareness is on
SWITCH_TIMES_KEPT = 4096  # switch-handler timings kept for the summary at quit
# Reasons for ``suspend_awareness`` that are the user's own withdrawal: the
# stint in progress is dropped and the sink is told to forget what is
# unfinished. Any other reason ("paused", "hidden", "quit") ends the stint and
# hands it to the sink.
WITHDRAWAL_REASONS = frozenset({"pause_hour"})
# Milestone 2: how often the open sitting is sent to memory as it stands, so
# that a crash loses at most this much of it.
SITTING_FLUSH_SECONDS = 300.0
# ``moyena.memory.activity.WOKE``, repeated here so that nothing of memory is
# imported while it is off; a test holds the two together.
_WOKE = "woke"


class StateController(QObject):
    def __init__(
        self,
        bus: EventBus,
        *,
        activity_source: ActivitySource | None = None,
        sleep_detector: SleepDetector | None = None,
        policy_config: PolicyConfig | None = None,
        interval: float = 1.0,
        clock: Clock = time.monotonic,
        absence_confirmed: Callable[[], bool] = lambda: False,
        app_sensor: AppSensor | None = None,
        feedback: FeedbackSink | None = None,
        camera_present: Callable[[], bool | None] = lambda: None,
        today: Callable[[], date] = date.today,
        stint_sink: StintSink | None = None,
        memory_port: MemoryPort | None = None,
        sitting: SittingRecorder | None = None,
        recall_gate: RecallGate | None = None,
    ) -> None:
        """``absence_confirmed``: the presence logic's verdict that nobody is
        in view (``PresenceTracker.absence_confirmed``). ``app_sensor``: the
        front-app sensor (``create_app_sensor()`` by default; constructing it
        reads nothing). ``feedback``: the policy's feedback sink (the opt-in
        ``FeedbackStore``). ``camera_present``: a face in view (True), none
        (False), or None when the camera is off or unsure. ``stint_sink``:
        where the tracker hands finished stints and what to forget (Milestone
        2; nothing is kept anywhere without one). ``memory_port``: persistent
        memory, told the time once a tick. ``sitting``: the recorder that
        turns activity samples into sittings. ``recall_gate``: what the
        policy asks before she says something of her own. All three are None
        when memory is off, and then nothing here touches memory. Its
        ``launched_at`` and this controller's ``clock`` must be one clock."""
        super().__init__()
        self._memory_port = memory_port
        self._sitting = sitting
        self._recall_gate = recall_gate
        self._memory_activity = False  # the user's Activity choice, until told
        self._memory_apps = False  # and the Apps choice
        self._sitting_flush_at: float | None = None
        # What the sitting recorder was last told about why nothing is read.
        self._sitting_withdrawn = True  # App Awareness starts off
        self._sitting_reasons: frozenset[str] = frozenset()
        self.memory_faults = 0  # calls into memory that raised
        self._bus = bus
        self._clock = clock
        self._today = today
        self._absence_confirmed = absence_confirmed
        self._camera_present = camera_present
        self.source = activity_source or create_activity_source()
        self._sleep = sleep_detector or SleepDetector()
        # Milestone 1: App Awareness, off until ``set_awareness`` says otherwise.
        self.sensor: AppSensor = app_sensor if app_sensor is not None else create_app_sensor()
        self.tracker = AppTracker(sink=stint_sink)
        self.memory = WorkingMemory()
        self._awareness = AwarenessSettings()  # the user's settings
        self._applied = AwarenessSettings()  # what the parts run with (off while suspended)
        self._suspended: set[str] = set()  # "paused", "hidden", "pause_hour"
        self._next_poll: float | None = None
        self._locked: bool | None = None
        self._switch_ms: deque[float] = deque(maxlen=SWITCH_TIMES_KEPT)
        self._switch_first_ms: float | None = None
        self._switch_count = 0
        self._switch_max_ms = 0.0
        self._handler_ms: deque[float] = deque(maxlen=SWITCH_TIMES_KEPT)
        self._handler_first_ms: float | None = None
        self._handler_max_ms = 0.0
        self._switch_parts: tuple[float, float, float] | None = None  # read, tracker, CPU (ms)
        self._slowest_parts: tuple[float, float, float] | None = None  # of the slowest switch
        self.engine = HumanStateEngine(
            policy=BehaviourPolicy(
                policy_config,
                feedback=feedback,
                mark_offered=self.memory.mark_offered,
                proactive_gate=None if recall_gate is None else recall_gate.blocks,
            ),
            activity_available=self.source.idle_available,
            lock_available=self.source.lock_available,
        )
        self.last: EngineOutput | None = None
        self.tick_seconds: list[float] = []  # recent tick costs, for diagnostics
        # Per-stage wall times (s) of recent ticks, for profiling (Phase 3.1).
        self.tick_stages: deque[dict[str, float]] = deque(maxlen=3600)
        self._timer = QTimer(self)
        self._timer.setInterval(max(1, round(interval * 1000)))
        self._timer.timeout.connect(self.tick)
        self._unsubscribe = [
            bus.subscribe(PerceptionObservation, self._on_observation),
            bus.subscribe(PresenceChanged, lambda e: self.engine.on_camera_presence(e.current)),
            bus.subscribe(CameraStateChanged, self._on_camera_state),
            bus.subscribe(PausedChanged, self._on_paused),
            bus.subscribe(VisibilityChanged, self._on_visibility),
        ]

    # -- control -------------------------------------------------------------

    def start(self) -> None:
        self.engine.on_system(SystemEvent(SystemEventKind.APP_STARTED, self._clock()))
        self._sleep.poll()
        self._timer.start()
        self.tick()

    def stop(self) -> None:
        self._timer.stop()
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        now = self._clock()
        self.engine.forget_camera_data(now)  # nothing biometric outlives the session
        # Quit is a suspension, not a request to forget: the stint in progress
        # is ended and handed to the sink here, and stays handed over. So the
        # tracker is not cleared after it (``clear`` is the user's "forget").
        self._suspended.add("quit")
        self._apply(now)  # no app is read or kept after quit
        self._flush_memory()  # the last sitting is with memory before the app closes it
        self.memory.clear(now)
        self.engine.policy.drop_asked("quit")
        self.last = None
        closer = getattr(self.source, "close", None)
        if callable(closer):
            closer()

    @property
    def quiet(self) -> bool:
        return self.engine.policy.quiet

    def set_quiet(self, quiet: bool) -> None:
        self.engine.policy.set_quiet(quiet)
        log.info("Quiet mode %s", "on" if quiet else "off")

    def dismiss(self) -> None:
        self.engine.policy.dismiss(self._clock())
        log.info("Break suggestion dismissed")

    def reset_baseline(self) -> None:
        self.engine.reset_baseline()
        log.info("Personal baseline reset")

    # -- Milestone 1: App Awareness --------------------------------------------

    @property
    def policy(self) -> BehaviourPolicy:
        return self.engine.policy

    @property
    def engagement(self) -> EngagementStats:
        """The policy's engagement counters (opportunities, conversations
        started, suppressions and their reasons, gaps), for the diagnostics
        panel and the log at quit. Kinds and numbers only: never an app."""
        return self.engine.policy.engagement

    @property
    def awareness(self) -> AwarenessSettings:
        """The user's App Awareness settings, as last given to ``set_awareness``."""
        return self._awareness

    @property
    def awareness_active(self) -> bool:
        """On and not suspended: the sensor may be read."""
        return self._applied.enabled

    @property
    def awareness_suspended(self) -> frozenset[str]:
        return frozenset(self._suspended)

    @property
    def front_category(self) -> AppCategory | None:
        """The kind of app in front, for the character's surroundings: None
        while App Awareness is off or suspended, for a private app, and when
        it is not known. Never which app."""
        if not self.awareness_active:
            return None
        front = self.memory.front_app(self._clock())
        return None if front is None or front.is_private else front.category

    def set_awareness(self, settings: AwarenessSettings) -> list[int]:
        """Apply the user's App Awareness settings at once (start and every
        change). Returns the ids of bubbles withdrawn because they might
        name an app (already published as ``OfferWithdrawn``)."""
        self._awareness = settings
        return self._apply(self._clock())

    def suspend_awareness(self, reason: str, suspended: bool) -> list[int]:
        """Hold App Awareness off for ``reason`` without changing the user's
        setting; resuming starts from nothing. The reason says what becomes
        of the stint in progress: "paused", "hidden" and "quit" end it and
        hand it to the stint sink; "pause_hour" (``WITHDRAWAL_REASONS``) is
        the user's withdrawal, so it is dropped and the sink is told to
        forget what is unfinished."""
        if suspended == (reason in self._suspended):
            return []
        if suspended:
            self._suspended.add(reason)
        else:
            self._suspended.discard(reason)
        return self._apply(self._clock())

    def clear_awareness(self) -> list[int]:
        """ "Clear what Moyena knows": every app record in the tracker, the
        memory and the policy goes now, and the tracker tells the stint sink
        to forget what is unfinished; settings stay."""
        now = self._clock()
        self.tracker.clear()
        self._forget_sitting()
        self.memory.clear(now)
        log.info("App Awareness data cleared")
        return self._forget(now, "app context cleared")

    def _apply(self, now: float) -> list[int]:
        old = self._applied
        user = self._awareness
        new = replace(user, enabled=user.enabled and not self._suspended)
        self._applied = new
        # The order matters: nothing may be read for an app made private
        # before the sensor knows, and the policy last, once the memory is right.
        self.sensor.set_settings(new)
        # The tracker is told why nothing is read. Off for it means the user
        # withdrew (the setting, or "pause for an hour"): the stint in
        # progress is dropped and the sink forgets what is unfinished. Any
        # other reason only suspends it: the stint is ended and handed over.
        # The private list reaches it either way.
        user_paused = bool(self._suspended & WITHDRAWAL_REASONS)
        self.tracker.set_settings(replace(user, enabled=user.enabled and not user_paused))
        if self._suspended - WITHDRAWAL_REASONS:
            self.tracker.suspend(now)
        else:
            self.tracker.resume()
        self._tell_sitting()  # after the tracker: the stint it ended belongs to the sitting
        self.memory.set_settings(new, now)
        # The policy drops its own app context, pending requests and any open
        # bubble naming an app that is now private or no longer read (it calls
        # forget_app_context itself), and returns the requests to take down.
        # The tracker and the working memory scrubbed theirs just above.
        withdrawn = self._take_down(
            self.engine.policy.apply_awareness(new, now), "app awareness changed"
        )
        if new.enabled and not old.enabled:
            self._next_poll = None
            self.poll_app(now)  # the warm-up read, and the first reading
        elif not new.enabled:
            self._next_poll = None
        if old.enabled != new.enabled:
            log.info("App Awareness %s", "on" if new.enabled else "off")
        return withdrawn

    def _forget(self, now: float, reason: str) -> list[int]:
        return self._take_down(self.engine.policy.forget_app_context(now), reason)

    def _take_down(self, ids: list[int], reason: str) -> list[int]:
        for request_id in ids:
            log.info("Offer #%d withdrawn: %s", request_id, reason)  # categorical
            self._bus.publish(OfferWithdrawn(request_id, reason))
        return ids

    # -- Milestone 2: persistent memory ------------------------------------------

    @property
    def memory_activity_on(self) -> bool:
        """The user's Activity choice for memory, as last given."""
        return self._memory_activity

    @property
    def memory_apps_on(self) -> bool:
        """The user's Apps choice for memory, as last given."""
        return self._memory_apps

    def set_memory_choices(self, activity: bool, apps: bool) -> None:
        """The user's Activity and Apps choices for memory: at start, when
        consent is given and at every change. Both are off until this is
        called, so no sitting is recorded before the app has said so.
        ``activity`` goes to the sitting recorder with every sample;
        ``apps`` is kept for whoever asks (``memory_apps_on``)."""
        self._memory_activity = bool(activity)
        self._memory_apps = bool(apps)

    def set_memory(
        self,
        *,
        memory_port: MemoryPort | None = None,
        sitting: SittingRecorder | None = None,
        recall_gate: RecallGate | None = None,
    ) -> None:
        """Memory was turned on or off while Moyena runs: the parts the
        constructor takes, replaced together (all None: off). A recorder
        that is replaced forgets what it had not finished. The stint sink
        is the tracker's and stays the one given at the start."""
        old = self._sitting
        if old is not None and old is not sitting:
            self._forget_sitting()
        self._memory_port = memory_port
        self._sitting = sitting
        self._recall_gate = recall_gate
        self._sitting_flush_at = None
        self.engine.policy.set_proactive_gate(None if recall_gate is None else recall_gate.blocks)

    def _memory_fault(self, exc: Exception) -> None:
        """Memory raised. Counted, and logged once by the kind of error
        only: a message could carry a value, and a broken part fails on
        every tick."""
        self.memory_faults += 1
        if self.memory_faults == 1:
            log.warning("Memory failed in the state controller (%s)", type(exc).__name__)

    def _observe(self, obs: ForegroundObservation) -> None:
        """A reading of the front app goes to the tracker. With memory on, a
        private app, or one that could not be read and so might be private,
        is passed to the sitting recorder at once: it may be gone again
        before the next sample."""
        self.tracker.observe(obs)
        sitting = self._sitting
        if sitting is None:
            return
        front = self.tracker.activity(obs.at).current  # as the tracker took it
        if front is None or front.is_private:
            try:
                sitting.private_seen()
            except Exception as exc:
                self._memory_fault(exc)

    def _tell_sitting(self) -> None:
        """The sitting recorder hears why nothing is read, as the tracker
        just did: the user's withdrawal drops what is unfinished, any other
        new reason ends the sitting and hands it over. Each is said once."""
        user = self._awareness
        withdrawn = not user.enabled or bool(self._suspended & WITHDRAWAL_REASONS)
        reasons = frozenset(self._suspended - WITHDRAWAL_REASONS)
        newly_withdrawn = withdrawn and not self._sitting_withdrawn
        added = reasons - self._sitting_reasons
        self._sitting_withdrawn, self._sitting_reasons = withdrawn, reasons
        sitting = self._sitting
        if sitting is None:
            return
        try:
            if newly_withdrawn:
                sitting.forget()
            for reason in sorted(added):
                sitting.suspend(reason)
        except Exception as exc:
            self._memory_fault(exc)

    def _forget_sitting(self) -> None:
        sitting = self._sitting
        if sitting is None:
            return
        try:
            sitting.forget()
        except Exception as exc:
            self._memory_fault(exc)

    def _flush_memory(self) -> None:
        """Quit: what the recorder still holds goes to the port, and the
        port is asked to write what is waiting."""
        sitting, port = self._sitting, self._memory_port
        try:
            if sitting is not None:
                sitting.flush()
        except Exception as exc:
            self._memory_fault(exc)
        try:
            if port is not None:
                port.flush()
        except Exception as exc:
            self._memory_fault(exc)

    def _feed_memory(
        self, now: float, sample: ActivitySample, woke: bool, front: AppIdentity | None
    ) -> None:
        """One tick for memory: a sample for the sitting recorder, then the
        time for the port. ``front`` is the front app as the tracker has it
        after this tick's readings: None when it is not known."""
        sitting, port = self._sitting, self._memory_port
        if sitting is None and port is None:
            return  # memory is off: not even a clock is read
        wall, monotonic = time.time(), time.monotonic()
        if sitting is not None:
            try:
                sitting.sample(
                    now,
                    wall,
                    idle_seconds=sample.idle_seconds,
                    locked=sample.screen_locked is True,
                    awake_event=_WOKE if woke else None,
                    private_in_front=front is None or front.is_private,
                    awareness_on=self._applied.enabled,
                    activity_on=self._memory_activity,
                )
                if self._sitting_flush_at is None:
                    self._sitting_flush_at = now + SITTING_FLUSH_SECONDS
                elif now >= self._sitting_flush_at:
                    self._sitting_flush_at = now + SITTING_FLUSH_SECONDS
                    sitting.flush()
            except Exception as exc:
                self._memory_fault(exc)
        if port is not None:
            try:
                port.tick(wall, monotonic)
            except Exception as exc:
                self._memory_fault(exc)

    def poll_app(self, now: float | None = None) -> None:
        """A reconciliation read of the front app (start, turn-on, wake,
        unlock, every ``APP_POLL_SECONDS``). Nothing is read while awareness
        is off or suspended or the screen is known to be locked."""
        if not self._applied.enabled or self._locked is True:
            return
        at = self._clock() if now is None else now
        self._next_poll = at + APP_POLL_SECONDS
        obs = self.sensor.read(at, ForegroundSource.POLL)
        if obs is not None:
            self._observe(obs)

    def on_app_switched(self) -> bool:
        """The switch watcher's callback: read the front app (SWITCH) and
        hand it to the tracker. False (and nothing read) while awareness is
        off or suspended or the screen is locked."""
        if not self._applied.enabled or self._locked is True:
            return False
        pc = time.perf_counter
        started, cpu0 = pc(), time.thread_time()
        obs = self.sensor.read(self._clock(), ForegroundSource.SWITCH)
        read = pc()
        if obs is not None:
            self._observe(obs)
        # Where this switch's time went: a long read with little CPU time is
        # the UI thread waiting (on macOS, or for its turn), not work.
        self._switch_parts = (
            (read - started) * 1000.0,
            (pc() - read) * 1000.0,
            (time.thread_time() - cpu0) * 1000.0,
        )
        return True

    def note_switch_time(self, ms: float, handler_ms: float | None = None) -> None:
        """Time on the UI thread for one switch, for the summary at quit:
        ``ms`` covers the awareness work alone (front-app read, tracker,
        memory), which is what the per-switch budget is about; ``handler_ms``
        is the whole switch handler, including the arrival jump that every
        switch already played before App Awareness existed."""
        if self._switch_first_ms is None:
            self._switch_first_ms = ms
        self._switch_count += 1
        if ms >= self._switch_max_ms:
            self._switch_max_ms = ms
            self._slowest_parts = self._switch_parts
        self._switch_ms.append(ms)
        if handler_ms is not None:
            if self._handler_first_ms is None:
                self._handler_first_ms = handler_ms
            self._handler_max_ms = max(self._handler_max_ms, handler_ms)
            self._handler_ms.append(handler_ms)

    def switch_timing_summary(self) -> str | None:
        """Count, first, median and maximum time (ms) of the awareness work
        per switch, where the slowest one's time went, then the same figures
        for the whole handler when it was timed; numbers only. None before
        the first switch."""
        if self._switch_first_ms is None:
            return None
        summary = (
            f"App switch reads: {self._switch_count}, first {self._switch_first_ms:.2f} ms, "
            f"median {statistics.median(self._switch_ms):.2f} ms, "
            f"max {self._switch_max_ms:.2f} ms"
        )
        if self._slowest_parts is not None:
            read, tracker, cpu = self._slowest_parts
            summary += (
                f"; slowest: read {read:.2f} ms, tracker {tracker:.2f} ms, CPU time {cpu:.2f} ms"
            )
        if self._handler_first_ms is not None:
            summary += (
                f"; whole handler with arrival jump: first {self._handler_first_ms:.2f} ms, "
                f"median {statistics.median(self._handler_ms):.2f} ms, "
                f"max {self._handler_max_ms:.2f} ms"
            )
        return summary

    def _camera_face(self) -> bool | None:
        try:
            value = self._camera_present()
        except Exception as exc:  # unknown rather than a broken tick
            log.warning("Camera presence unavailable (%s)", type(exc).__name__)
            return None
        return value if isinstance(value, bool) else None

    def _feed_awareness(
        self, now: float, sample: ActivitySample, woke: SystemEvent | None
    ) -> AppActivity:
        """Tracker, memory and policy context, before the policy decides.
        Returns what the tracker knows after this tick's readings."""
        tracker, memory = self.tracker, self.memory
        if woke is not None:
            tracker.system_event(SystemEventKind.WOKE, now, woke.seconds)
            memory.note_wake(now)
        was_locked, self._locked = self._locked, sample.screen_locked
        today = self._today()
        tracker.sample(now, sample.idle_seconds, sample.screen_locked, today=today)
        if woke is not None or (was_locked is True and sample.screen_locked is False):
            self.poll_app(now)  # after a wake or an unlock the front app is unknown
        elif self._applied.enabled and (self._next_poll is None or now >= self._next_poll):
            self.poll_app(now)
        activity = tracker.activity(now)
        memory.update(activity, today=today, camera_present=self._camera_face())
        # Only moments the policy has a topic for: a newer moment kind waits
        # for its dialogue rather than stopping the tick.
        moments = [m for m in memory.moments(now) if m.moment in MOMENT_TOPIC]
        self.engine.policy.set_context(now, moments, memory.front_app(now))
        return activity

    # -- events --------------------------------------------------------------

    def _on_observation(self, obs: PerceptionObservation) -> None:
        self.engine.on_observation(obs)
        self.engine.on_camera_absence(self._absence_confirmed())

    def _on_camera_state(self, event: CameraStateChanged) -> None:
        self.engine.on_camera_state(event.current, self._clock())
        if event.current in CAMERA_OFF and self.last is not None:
            # Nothing camera-derived may wait for the next tick to be dropped.
            self.last = self.engine.without_camera(self.last)
            self._bus.publish(HumanStateUpdated(self.last))
        self._withdraw()

    def _withdraw(self) -> None:
        """Take down offers on screen whose basis is gone (policy decides)."""
        for request_id, reason in self.engine.policy.withdrawals(self._clock()):
            log.info("Offer #%d withdrawn: %s", request_id, reason)  # categorical
            self._bus.publish(OfferWithdrawn(request_id, reason))

    def _on_paused(self, event: PausedChanged) -> None:
        kind = SystemEventKind.APP_PAUSED if event.paused else SystemEventKind.APP_RESUMED
        self.engine.on_system(SystemEvent(kind, self._clock()))
        self.suspend_awareness("paused", event.paused)  # paused: no app is read

    def _on_visibility(self, event: VisibilityChanged) -> None:
        kind = SystemEventKind.APP_SHOWN if event.visible else SystemEventKind.APP_HIDDEN
        self.engine.on_system(SystemEvent(kind, self._clock()))
        self.suspend_awareness("hidden", not event.visible)  # hidden: no app is read

    def tick(self) -> None:
        pc = time.perf_counter
        started, cpu0 = pc(), time.thread_time()
        woke = self._sleep.poll()
        if woke is not None:
            log.info("System woke after %.0f s asleep", woke.seconds or 0.0)
            self.engine.on_system(woke)
            self.engagement.reset_gap()  # the time asleep is not a gap between conversations
        t1 = pc()
        sample = self.source.sample()
        t2 = pc()
        now = self._clock()
        self.engine.on_activity(sample)
        self.engine.on_camera_absence(self._absence_confirmed())
        activity = self._feed_awareness(now, sample, woke)
        self._feed_memory(now, sample, woke is not None, activity.current)
        out = self.engine.tick(now)
        t3 = pc()
        self.last = out
        for t in out.transitions:  # categorical: never a measurement
            log.info("State %s", t)
        self.tick_seconds = [*self.tick_seconds[-59:], t3 - started]
        self._bus.publish(HumanStateUpdated(out))
        self._withdraw()
        if out.decision.proactive:
            log.info("Decision %s: %s", out.decision.kind.value, out.decision.reason)
            self._bus.publish(BehaviourDecided(out.decision))
        t4 = pc()
        self.tick_stages.append(
            {
                "at": started,
                "sleep_poll": t1 - started,
                "sensor_poll": t2 - t1,
                "engine": t3 - t2,
                "publish": t4 - t3,
                "total": t4 - started,
                "cpu": time.thread_time() - cpu0,
            }
        )
