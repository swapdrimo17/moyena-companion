"""Milestone 2, the stint forget hook: what the stint sink is handed and told.

Nothing is stored at this stage. ``RecordingSink`` lists, in order, every
stint the tracker hands over and every scope it is told to forget, and the
tests follow the table "What happens to the unfinished stint":

* quit, hide, pause of Moyena, lock, sleep: ended and handed over;
* App Awareness turned off, "Clear what Moyena knows", pause for an hour:
  dropped, and the sink is told ``ForgetUnfinished``;
* an app marked private: ``ForgetStintsOfApp`` with its bundle id in lower
  case, whether or not anything is being read at that moment.

The first half drives the tracker alone, the second the state controller,
which is what tells the tracker why reading stops. The canary app
(com.zzcanary.app, "ZZCANARY App") must never reach the sink as a stint.
"""

from __future__ import annotations

import logging
import os
from datetime import date

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")

from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    ForgetStintsOfApp,
    ForgetUnfinished,
    StintForget,
)
from moyena.awareness.tracker import MAX_SAMPLE_GAP, AppTracker
from moyena.core.event_bus import EventBus
from moyena.core.events import PausedChanged, VisibilityChanged
from moyena.state.activity import ActivitySample, SleepDetector, SystemEventKind
from moyena.ui.state_controller import WITHDRAWAL_REASONS, StateController
from tests.conftest import FakeClock

SWITCH, POLL = ForegroundSource.SWITCH, ForegroundSource.POLL

CANARY_ID = "com.zzcanary.app"
CANARY = AppIdentity(CANARY_ID, "ZZCANARY App", AppCategory.OTHER)
EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
BROWSER = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)

ON = AwarenessSettings(enabled=True)
OFF = AwarenessSettings(enabled=False)
DAY = date(2026, 12, 17)
UNFINISHED = ForgetUnfinished()


def private(*ids: str, enabled: bool = True) -> AwarenessSettings:
    return AwarenessSettings(enabled=enabled, private_apps=frozenset(ids))


class RecordingSink:
    """Everything the tracker hands over or asks to forget, in order."""

    def __init__(self) -> None:
        self.events: list[AppStint | StintForget] = []

    def record_stint(self, stint: AppStint) -> None:
        self.events.append(stint)

    def forget(self, scope: StintForget) -> None:
        self.events.append(scope)

    @property
    def stints(self) -> list[AppStint]:
        return [e for e in self.events if isinstance(e, AppStint)]

    @property
    def forgotten(self) -> list[StintForget]:
        return [e for e in self.events if not isinstance(e, AppStint)]


class ForgetfulSink(RecordingSink):
    """Keeps stints, but fails whenever it is told to forget."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = 0

    def forget(self, scope: StintForget) -> None:
        self.asked += 1
        raise RuntimeError(f"cannot forget {scope!r} (ZZCANARY App, {CANARY_ID})")


def see(
    t: AppTracker, at: float, app: AppIdentity | None, source: ForegroundSource = SWITCH
) -> None:
    t.observe(ForegroundObservation(at, app, source))


def run(t: AppTracker, start: float, end: float, *, locked: bool = False) -> None:
    """Samples once a second from ``start`` to ``end`` inclusive, with input."""
    at = start
    while at <= end + 1e-9:
        t.sample(at, 0.0, locked, today=DAY)
        at += 1.0


def in_the_editor(sink: RecordingSink, settings: AwarenessSettings = ON) -> AppTracker:
    """A tracker ten seconds into an editor stint, nothing handed over yet."""
    t = AppTracker(settings, sink)
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    sink.events.clear()  # the settings at construction may name private apps
    return t


EDITOR_STINT = AppStint(EDITOR, 0.0, 10.0, 10.0)


# == The tracker alone ==============================================================

# -- the table, row by row ------------------------------------------------------------


def test_suspending_ends_the_stint_in_progress_and_hands_it_over() -> None:
    # Quit, hide and pause of Moyena: observed with consent, so it is kept.
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.suspend(10.0)
    assert sink.events == [EDITOR_STINT]


def test_a_lock_ends_the_stint_in_progress_and_hands_it_over() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.system_event(SystemEventKind.LOCKED, 10.0)
    assert sink.events == [EDITOR_STINT]


def test_a_sleep_ends_the_stint_in_progress_and_hands_it_over() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.system_event(SystemEventKind.WOKE, 11.0, 3600.0)
    assert sink.events == [EDITOR_STINT]  # ended at the last sample before the sleep


def test_turning_app_awareness_off_drops_the_stint_and_tells_the_sink() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.set_settings(OFF)
    assert sink.events == [UNFINISHED]
    assert t.activity(10.0).current is None


def test_clear_drops_the_stint_and_tells_the_sink() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.clear()
    assert sink.events == [UNFINISHED]
    assert t.activity(10.0) == AppActivity(10.0, None, None, 0.0, 0, None, None, ())


def test_an_app_marked_private_is_named_to_the_sink_in_lower_case() -> None:
    sink = RecordingSink()
    t = AppTracker(ON, sink)
    see(t, 0.0, CANARY)
    run(t, 0.0, 10.0)
    see(t, 10.0, EDITOR)  # the canary's stint went to the sink before it was private
    run(t, 11.0, 20.0)
    see(t, 20.0, CANARY)
    run(t, 21.0, 30.0)
    assert sink.events == [AppStint(CANARY, 0.0, 10.0, 10.0), AppStint(EDITOR, 10.0, 20.0, 10.0)]
    sink.events.clear()
    t.set_settings(private(" Com.ZZCanary.App "))
    # Its last stretch is handed over as time of no app (a sink that counted
    # it takes it out of its totals), and then the app is named to forget.
    told = [AppStint(PRIVATE_APP, 20.0, 30.0, 10.0), ForgetStintsOfApp(CANARY_ID)]
    assert sink.events == told
    assert t.activity(30.0).current is PRIVATE_APP  # scrubbed here in the same call
    run(t, 31.0, 40.0)
    see(t, 40.0, EDITOR)
    assert sink.events == told  # and nothing of it after that


# -- suspend and resume ---------------------------------------------------------------


def test_suspending_drops_what_is_in_ram_like_turning_off_does() -> None:
    # Milestone 1.1: nothing about an app stays in RAM while nothing is read.
    suspended = in_the_editor(RecordingSink())
    see(suspended, 10.0, BROWSER)
    run(suspended, 11.0, 20.0)
    off = in_the_editor(RecordingSink())
    see(off, 10.0, BROWSER)
    run(off, 11.0, 20.0)
    suspended.suspend(20.0)
    off.set_settings(OFF)
    assert suspended.activity(20.0) == off.activity(20.0)
    assert suspended.activity(20.0).recent == () and not suspended.enabled


def test_a_reading_while_suspended_is_ignored_and_resuming_starts_from_nothing() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.suspend(10.0)
    see(t, 11.0, BROWSER)
    run(t, 11.0, 20.0)
    assert t.activity(20.0).current is None
    t.resume()
    assert t.enabled and t.activity(20.0).current is None
    see(t, 20.0, BROWSER, POLL)
    run(t, 21.0, 30.0)
    assert t.activity(30.0).switches_last_5_min == 0  # the editor is not the app before
    see(t, 30.0, EDITOR)
    assert sink.events == [EDITOR_STINT, AppStint(BROWSER, 20.0, 30.0, 10.0)]


def test_suspending_twice_hands_the_stint_over_once() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.suspend(10.0)
    t.suspend(12.0)
    assert sink.events == [EDITOR_STINT]


def test_suspending_after_a_stall_ends_the_stint_at_the_last_sample() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.suspend(10.0 + MAX_SAMPLE_GAP + 600.0)  # the time nobody sampled never counts
    assert sink.events == [EDITOR_STINT]


def test_suspending_with_a_private_app_in_front_hands_over_nothing() -> None:
    sink = RecordingSink()
    t = AppTracker(private(CANARY_ID), sink)
    sink.events.clear()
    see(t, 0.0, CANARY)
    run(t, 0.0, 10.0)
    t.suspend(10.0)
    assert sink.events == []


def test_suspending_while_off_hands_over_and_forgets_nothing() -> None:
    sink = RecordingSink()
    t = AppTracker(OFF, sink)
    t.suspend(5.0)
    t.resume()
    assert sink.events == []


# -- the user's withdrawal -------------------------------------------------------------


def test_off_from_the_start_tells_the_sink_nothing() -> None:
    sink = RecordingSink()
    AppTracker(None, sink)
    AppTracker(OFF, sink).set_settings(OFF)
    assert sink.events == []


def test_turning_off_tells_the_sink_once() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.set_settings(OFF)
    t.set_settings(AwarenessSettings(enabled=False, generic_names=True))
    assert sink.events == [UNFINISHED]


def test_turning_off_while_suspended_still_tells_the_sink() -> None:
    # Hidden, then App Awareness turned off: the stint handed over when hiding
    # stays handed over, and the withdrawal is still passed on.
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.suspend(10.0)
    t.set_settings(OFF)
    assert sink.events == [EDITOR_STINT, UNFINISHED]


def test_clear_tells_the_sink_whatever_the_tracker_is_doing() -> None:
    for prepare in (lambda t: None, lambda t: t.suspend(10.0), lambda t: t.set_settings(OFF)):
        sink = RecordingSink()
        t = in_the_editor(sink)
        prepare(t)
        sink.events.clear()
        t.clear()
        assert sink.events == [UNFINISHED]


# -- an app marked private while nothing is read (fault A) --------------------------------


def test_an_app_marked_private_while_app_awareness_is_off_is_reported() -> None:
    sink = RecordingSink()
    t = in_the_editor(sink)
    t.set_settings(OFF)
    sink.events.clear()
    t.set_settings(private("COM.ZZCANARY.APP", enabled=False))
    assert sink.events == [ForgetStintsOfApp(CANARY_ID)]


def test_an_app_marked_private_while_suspended_is_reported() -> None:
    sink = RecordingSink()
    t = AppTracker(ON, sink)
    see(t, 0.0, CANARY)
    run(t, 0.0, 10.0)
    t.suspend(10.0)  # handed over: it was not private then
    assert sink.events == [AppStint(CANARY, 0.0, 10.0, 10.0)]
    t.set_settings(private(CANARY_ID))
    assert sink.events[1:] == [ForgetStintsOfApp(CANARY_ID)]


def test_a_tracker_that_was_never_on_still_reports_a_private_app() -> None:
    sink = RecordingSink()
    t = AppTracker(None, sink)
    t.set_settings(private(CANARY_ID, enabled=False))
    assert sink.events == [ForgetStintsOfApp(CANARY_ID)]


def test_only_apps_new_to_the_private_list_are_reported() -> None:
    sink = RecordingSink()
    t = AppTracker(private("b.two", "A.One"), sink)
    # The first settings name the whole list: what a sink holds is not known.
    assert sink.events == [ForgetStintsOfApp("a.one"), ForgetStintsOfApp("b.two")]
    sink.events.clear()
    t.set_settings(private("a.one", " B.TWO ", "c.three"))
    assert sink.events == [ForgetStintsOfApp("c.three")]
    t.set_settings(private("a.one", "b.two", "c.three", "C.Three"))
    t.set_settings(private("a.one"))  # taken off the list: nothing to forget
    assert sink.events == [ForgetStintsOfApp("c.three")]
    t.set_settings(private("a.one", "c.three"))  # and put back
    assert sink.events == [ForgetStintsOfApp("c.three")] * 2


def test_a_blank_private_entry_is_not_reported() -> None:
    sink = RecordingSink()
    AppTracker(private("  ", ""), sink)
    assert sink.events == []


# -- a sink that fails to forget ---------------------------------------------------------


def test_a_sink_that_fails_to_forget_breaks_nothing_and_logs_no_app(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    sink = ForgetfulSink()
    t = AppTracker(ON, sink)
    see(t, 0.0, CANARY)
    run(t, 0.0, 10.0)
    t.set_settings(private(CANARY_ID))  # fails
    assert t.activity(10.0).current is PRIVATE_APP  # the tracker scrubbed its own all the same
    see(t, 10.0, EDITOR)
    run(t, 11.0, 20.0)
    t.clear()  # fails
    assert t.activity(20.0).current is None
    see(t, 20.0, EDITOR, POLL)
    run(t, 21.0, 30.0)
    t.set_settings(private(CANARY_ID, enabled=False))  # fails
    t.set_settings(private(CANARY_ID))
    see(t, 30.0, EDITOR, POLL)
    run(t, 31.0, 40.0)
    see(t, 40.0, BROWSER)
    assert sink.asked == 3
    # The stretch of the app made private went over as time of no app; tracking goes on.
    assert sink.stints == [
        AppStint(PRIVATE_APP, 0.0, 10.0, 10.0),
        AppStint(EDITOR, 30.0, 40.0, 10.0),
    ]
    assert caplog.text.count("stint sink failed to forget (RuntimeError)") == 3
    assert "zzcanary" not in caplog.text.casefold()
    assert all(r.exc_info is None for r in caplog.records)  # no traceback with the message


# == The state controller: why reading stops ===============================================


class Sensor:
    """The front app as the real sensor reports it: a private app has no identity.
    ``hides`` False is a sensor that failed to hide it."""

    def __init__(self) -> None:
        self.front: AppIdentity | None = EDITOR
        self.settings = AwarenessSettings()
        self.hides = True

    def set_settings(self, settings: AwarenessSettings) -> None:
        self.settings = settings

    def read(self, at: float, source: ForegroundSource) -> ForegroundObservation | None:
        assert self.settings.enabled, "read while off"
        app = self.front
        listed = {b.strip().casefold() for b in self.settings.private_apps}
        if self.hides and app is not None and app.bundle_id.casefold() in listed:
            app = PRIVATE_APP
        return ForegroundObservation(at, app, source)


class Activity:
    idle_available = True
    lock_available = True

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.locked = False

    def sample(self) -> ActivitySample:
        return ActivitySample(self.clock(), 0.0, self.locked)


class Desk:
    """A state controller with a recording sink, on a fake clock that starts
    at 1000. ``asleep`` is the clock that keeps running while the Mac sleeps."""

    def __init__(self, sink: RecordingSink | None = None) -> None:
        self.sink = sink if sink is not None else RecordingSink()
        self.clock = FakeClock(1000.0)
        self.asleep = FakeClock(1000.0)
        self.bus = EventBus()
        self.sensor = Sensor()
        self.activity = Activity(self.clock)
        self.sc = StateController(
            self.bus,
            activity_source=self.activity,
            sleep_detector=SleepDetector(monotonic=self.clock, inclusive=self.asleep),
            clock=self.clock,
            app_sensor=self.sensor,
            today=lambda: DAY,
            stint_sink=self.sink,
        )
        self.sc.tick()

    def use(self, seconds: int) -> None:
        for _ in range(seconds):
            self.clock.advance(1.0)
            self.asleep.advance(1.0)
            self.sc.tick()

    def switch(self, app: AppIdentity | None) -> None:
        self.sensor.front = app
        self.sc.on_app_switched()

    def sleep(self, seconds: float) -> None:
        self.asleep.advance(seconds)  # the monotonic clock stops while asleep
        self.use(1)

    def lock(self) -> None:
        self.activity.locked = True
        self.use(1)

    def hide(self, hidden: bool = True) -> None:
        self.bus.publish(VisibilityChanged(not hidden))

    def pause(self, paused: bool = True) -> None:
        self.bus.publish(PausedChanged(paused))

    def pause_for_an_hour(self, paused: bool = True) -> None:
        self.sc.suspend_awareness("pause_hour", paused)


def at_work(settings: AwarenessSettings = ON) -> Desk:
    """Thirty seconds into an editor stint that began at 1000."""
    d = Desk()
    d.sc.set_awareness(settings)
    d.use(30)
    d.sink.events.clear()  # the first settings may name private apps
    return d


WORK = AppStint(EDITOR, 1000.0, 1030.0, 30.0)


def test_pause_for_an_hour_is_the_only_suspension_that_is_a_withdrawal() -> None:
    assert frozenset({"pause_hour"}) == WITHDRAWAL_REASONS


# -- the table, row by row ------------------------------------------------------------------


@pytest.mark.parametrize("cause", ["quit", "hide", "pause", "lock", "sleep"])
def test_quit_hide_pause_lock_and_sleep_end_the_stint_and_hand_it_over(cause: str) -> None:
    d = at_work()
    if cause == "quit":
        d.sc.stop()
    elif cause == "hide":
        d.hide()
    elif cause == "pause":
        d.pause()
    elif cause == "lock":
        d.lock()
    else:
        d.sleep(3600.0)
    ended = 1031.0 if cause == "lock" else 1030.0  # the lock was seen a second later
    assert d.sink.events == [AppStint(EDITOR, 1000.0, ended, 30.0)]


def test_app_awareness_turned_off_drops_the_stint_and_forgets_the_unfinished() -> None:
    d = at_work()
    d.sc.set_awareness(OFF)
    assert d.sink.events == [UNFINISHED]


def test_clear_what_moyena_knows_drops_the_stint_and_forgets_the_unfinished() -> None:
    d = at_work()
    d.sc.clear_awareness()
    assert d.sink.events == [UNFINISHED]
    d.use(60)  # still on: the next reading starts a new stint, from nothing
    d.switch(BROWSER)
    assert d.sink.events == [UNFINISHED, AppStint(EDITOR, 1060.0, 1090.0, 30.0)]


def test_pause_for_an_hour_drops_the_stint_and_forgets_the_unfinished() -> None:
    d = at_work()
    d.pause_for_an_hour()
    assert d.sink.events == [UNFINISHED]
    d.use(3600)
    d.pause_for_an_hour(False)
    d.use(10)
    d.switch(BROWSER)
    assert d.sink.events == [UNFINISHED, AppStint(EDITOR, 4630.0, 4640.0, 10.0)]


def test_an_app_marked_private_is_forgotten_by_the_sink() -> None:
    d = Desk()
    d.sensor.front = CANARY
    d.sc.set_awareness(ON)
    d.use(30)
    d.sc.set_awareness(private("Com.ZZCanary.App"))
    # First the stretch in progress, as time of no app; then the app to forget.
    told = [AppStint(PRIVATE_APP, 1000.0, 1030.0, 30.0), ForgetStintsOfApp(CANARY_ID)]
    assert d.sink.events == told
    d.use(30)
    d.switch(EDITOR)
    d.use(30)
    d.sc.stop()
    assert d.sink.events == [*told, AppStint(EDITOR, 1060.0, 1090.0, 30.0)]


# -- quit (fault B) ---------------------------------------------------------------------------


def test_quit_hands_over_the_stint_in_progress_and_forgets_nothing() -> None:
    d = at_work()
    d.switch(BROWSER)
    d.use(20)
    d.sc.stop()
    # The last stretch before quitting is the last thing the sink hears.
    assert d.sink.events == [WORK, AppStint(BROWSER, 1030.0, 1050.0, 20.0)]
    assert d.sink.forgotten == []
    now = d.clock()
    assert d.sc.tracker.activity(now).current is None and d.sc.tracker.activity(now).recent == ()
    assert d.sc.memory.front_app(now) is None  # nothing about an app stays in RAM


@pytest.mark.parametrize("how", ["off", "pause_hour"])
def test_quit_after_a_withdrawal_hands_over_nothing_more(how: str) -> None:
    d = at_work()
    if how == "off":
        d.sc.set_awareness(OFF)
    else:
        d.pause_for_an_hour()
    d.use(30)
    d.sc.stop()
    assert d.sink.events == [UNFINISHED]


def test_quit_while_hidden_hands_the_stint_over_once() -> None:
    d = at_work()
    d.hide()
    d.use(30)
    d.sc.stop()
    assert d.sink.events == [WORK]


# -- hide and pause, then back -------------------------------------------------------------------


@pytest.mark.parametrize("cause", ["hide", "pause"])
def test_back_from_hidden_or_paused_tracking_starts_from_nothing(cause: str) -> None:
    d = at_work()
    back = d.hide if cause == "hide" else d.pause
    back(True)
    now = d.clock()
    assert d.sc.tracker.activity(now).recent == ()  # in RAM everything goes, as before
    d.sensor.front = BROWSER
    d.use(60)  # nothing is read meanwhile
    back(False)
    d.use(10)
    # The editor from before is forgotten: the browser was not switched to.
    assert d.sc.tracker.activity(d.clock()).switches_last_5_min == 0
    d.switch(EDITOR)
    assert d.sink.events == [WORK, AppStint(BROWSER, 1090.0, 1100.0, 10.0)]


def test_hidden_and_paused_together_hand_the_stint_over_once() -> None:
    d = at_work()
    d.hide()
    d.pause()
    d.hide(False)
    assert d.sink.events == [WORK] and not d.sc.awareness_active
    d.pause(False)
    assert d.sc.awareness_active and d.sc.tracker.enabled


def test_a_withdrawal_while_hidden_keeps_the_stint_and_tells_the_sink() -> None:
    for withdraw in ("off", "pause_hour", "clear"):
        d = at_work()
        d.hide()
        if withdraw == "off":
            d.sc.set_awareness(OFF)
        elif withdraw == "pause_hour":
            d.pause_for_an_hour()
        else:
            d.sc.clear_awareness()
        assert d.sink.events == [WORK, UNFINISHED]


def test_hiding_during_a_pause_for_an_hour_hands_over_nothing() -> None:
    d = at_work()
    d.pause_for_an_hour()
    d.hide()
    d.pause_for_an_hour(False)  # the hour ends while hidden: still nothing is read
    assert d.sink.events == [UNFINISHED] and not d.sc.tracker.enabled
    d.hide(False)
    assert d.sc.tracker.enabled


# -- an app marked private while nothing is read (fault A) ----------------------------------------


@pytest.mark.parametrize("state", ["hidden", "paused", "pause_hour", "off"])
def test_an_app_marked_private_while_nothing_is_read_is_reported(state: str) -> None:
    d = Desk()
    d.sensor.front = CANARY
    d.sc.set_awareness(ON)
    d.use(30)
    d.switch(EDITOR)  # the canary's stint is with the sink
    d.use(30)
    user = ON
    if state == "hidden":
        d.hide()
    elif state == "paused":
        d.pause()
    elif state == "pause_hour":
        d.pause_for_an_hour()
    else:
        user = OFF
        d.sc.set_awareness(user)
    assert d.sink.stints[0] == AppStint(CANARY, 1000.0, 1030.0, 30.0)
    d.sink.events.clear()
    d.sc.set_awareness(private(CANARY_ID, enabled=user.enabled))
    assert d.sink.events == [ForgetStintsOfApp(CANARY_ID)]


# -- the private canary never reaches the sink -----------------------------------------------------


@pytest.mark.parametrize("sensor_hides", [True, False])
def test_a_private_app_never_reaches_the_sink_on_any_path(
    sensor_hides: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    d = Desk()
    d.sensor.hides = sensor_hides
    d.sensor.front = CANARY
    d.sc.set_awareness(private(CANARY_ID))
    paths = [
        d.hide,
        d.pause,
        d.lock,
        lambda: d.sleep(600.0),
        d.pause_for_an_hour,
        lambda: d.sc.set_awareness(private(CANARY_ID, enabled=False)),
        d.sc.clear_awareness,
        lambda: d.sc.set_awareness(private(CANARY_ID, "org.other.app")),
        d.sc.stop,
    ]
    for path in paths:
        # Back to reading, with the canary in front and the editor before it.
        d.activity.locked = False
        d.hide(False)
        d.pause(False)
        d.pause_for_an_hour(False)
        d.sc.set_awareness(private(CANARY_ID))
        d.use(2)
        d.switch(EDITOR)
        d.use(20)
        d.switch(CANARY)
        d.use(20)
        path()
        d.use(2)
    assert len(d.sink.stints) == len(paths)  # the editor's, once per round
    for stint in d.sink.stints:
        assert stint.app == EDITOR and stint.ended is not None
        assert stint.ended - stint.started == 20.0  # no private time in any figure
    # The sink hears of the canary only as something to forget, when it is listed.
    named = [e for e in d.sink.forgotten if isinstance(e, ForgetStintsOfApp)]
    assert named == [ForgetStintsOfApp(CANARY_ID), ForgetStintsOfApp("org.other.app")]
    assert "zzcanary" not in caplog.text.casefold()


# -- with no sink given, Milestone 1.1 -------------------------------------------------------------


def test_without_a_sink_the_controller_keeps_nothing_anywhere() -> None:
    clock = FakeClock(1000.0)
    sc = StateController(
        EventBus(),
        activity_source=Activity(clock),
        clock=clock,
        app_sensor=Sensor(),
        today=lambda: DAY,
    )
    sc.set_awareness(ON)
    for _ in range(30):
        clock.advance(1.0)
        sc.tick()
    assert sc.tracker.activity(clock()).current == EDITOR
    sc.suspend_awareness("hidden", True)
    assert sc.tracker.activity(clock()) == AppActivity(clock(), None, None, 0.0, 0, 0.0, False, ())
    sc.stop()
    assert sc.tracker.activity(clock()).recent == ()
