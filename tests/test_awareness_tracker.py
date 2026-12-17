"""The app tracker: stints, estimated active time, switches, privacy and bounds."""

from __future__ import annotations

import logging
from datetime import date

import pytest

from moyena.awareness.model import (
    PRIVATE_APP,
    AppActivity,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    StintForget,
)
from moyena.awareness.tracker import (
    ACTIVE_BELOW,
    MAX_SAMPLE_GAP,
    RECENT_MAX,
    AppTracker,
)
from moyena.state.activity import SystemEventKind
from moyena.state.estimation import ActivityConfig

SWITCH, POLL = ForegroundSource.SWITCH, ForegroundSource.POLL
LOCKED, UNLOCKED, WOKE = SystemEventKind.LOCKED, SystemEventKind.UNLOCKED, SystemEventKind.WOKE

CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.OTHER)
EDITOR = AppIdentity("com.microsoft.VSCode", "Code", AppCategory.CODE)
BROWSER = AppIdentity("com.apple.Safari", "Safari", AppCategory.BROWSER)
CHAT = AppIdentity("com.tinyspeck.slackmacgap", "Slack", AppCategory.MESSAGING)

ON = AwarenessSettings(enabled=True)
DAY = date(2026, 12, 15)


class ListSink:
    def __init__(self) -> None:
        self.stints: list[AppStint] = []
        self.forgotten: list[StintForget] = []

    def record_stint(self, stint: AppStint) -> None:
        self.stints.append(stint)

    def forget(self, scope: StintForget) -> None:
        self.forgotten.append(scope)


class BrokenSink:
    def record_stint(self, stint: AppStint) -> None:
        raise RuntimeError(f"cannot keep {stint.app.bundle_id} {stint.app.display_name}")

    def forget(self, scope: StintForget) -> None:
        raise RuntimeError(f"cannot forget {scope!r}")


def tracker(**settings: object) -> AppTracker:
    return AppTracker(AwarenessSettings(enabled=True, **settings))  # type: ignore[arg-type]


def see(
    t: AppTracker, at: float, app: AppIdentity | None, source: ForegroundSource = SWITCH
) -> None:
    t.observe(ForegroundObservation(at, app, source))


def run(
    t: AppTracker,
    start: float,
    end: float,
    *,
    idle: float | None = 0.0,
    locked: bool | None = False,
    today: date | None = DAY,
) -> None:
    """Samples once a second from ``start`` to ``end`` inclusive."""
    at = start
    while at <= end + 1e-9:
        t.sample(at, idle, locked, today=today)
        at += 1.0


def vars_of(t: AppTracker) -> dict[str, object]:
    """The tracker's app data: everything but the settings (which list private ids)."""
    return {k: v for k, v in vars(t).items() if k not in {"_settings", "_private"}}


def private(*ids: str) -> AwarenessSettings:
    return AwarenessSettings(enabled=True, private_apps=frozenset(ids))


# -- basics -------------------------------------------------------------------------


def test_the_active_threshold_is_the_activity_estimators() -> None:
    assert ACTIVE_BELOW == ActivityConfig().active_below == 60.0


def test_a_new_tracker_starts_empty() -> None:
    a = AppTracker().activity(5.0)
    assert a == AppActivity(5.0, None, None, 0.0, 0, None, None, ())


def test_a_restart_of_moyena_starts_empty() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 30.0)
    see(t, 30.0, BROWSER)
    restarted = tracker()
    a = restarted.activity(31.0)
    assert a.current is None and a.recent == () and a.switches_last_5_min == 0


def test_while_disabled_nothing_is_kept() -> None:
    t = AppTracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    see(t, 10.0, BROWSER)
    a = t.activity(11.0)
    assert a.current is None and a.recent == () and a.switches_last_5_min == 0
    assert a.idle_seconds == 0.0 and a.locked is False  # samples are not app data


def test_a_switch_ends_one_stint_and_starts_the_next() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    see(t, 10.0, BROWSER)
    run(t, 11.0, 15.0)
    a = t.activity(15.0)
    assert a.current == BROWSER and a.current_since == 10.0
    assert a.current_active_seconds == 5.0
    assert a.recent == (AppStint(EDITOR, 0.0, 10.0, 10.0),)
    assert a.switches_last_5_min == 1


def test_a_switch_to_the_same_app_is_not_a_switch() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    see(t, 5.0, EDITOR)
    a = t.activity(6.0)
    assert a.current_since == 0.0 and a.switches_last_5_min == 0 and a.recent == ()


# -- active time ----------------------------------------------------------------------


def test_active_time_counts_only_while_input_is_recent() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 100.0, idle=5.0)  # 100 s active
    run(t, 101.0, 200.0, idle=ACTIVE_BELOW)  # at the threshold: not active
    run(t, 201.0, 250.0, idle=30.0)  # 50 s active
    run(t, 251.0, 300.0, idle=None)  # unknown: not counted
    a = t.activity(300.0)
    assert a.current_active_seconds == pytest.approx(150.0)
    assert a.current_since == 0.0  # the stint itself is 300 s long


def test_active_time_starts_at_the_switch_not_at_the_sample_before() -> None:
    t = tracker()
    run(t, 0.0, 10.0)
    see(t, 10.5, EDITOR)
    run(t, 11.0, 13.0)
    assert t.activity(13.0).current_active_seconds == pytest.approx(2.5)


def test_active_time_is_not_counted_with_no_app_known() -> None:
    t = tracker()
    run(t, 0.0, 50.0)
    see(t, 50.0, EDITOR)
    assert t.activity(50.0).current_active_seconds == 0.0


# -- lock, sleep, wake and stalls ----------------------------------------------------


def test_lock_closes_the_stint_and_locked_time_never_counts() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 20.0)
    t.system_event(LOCKED, 20.0)
    run(t, 21.0, 100.0, idle=0.0, locked=True)
    see(t, 50.0, BROWSER)  # nothing in front matters while locked
    a = t.activity(100.0)
    assert a.current is None and a.locked is True
    assert a.recent == (AppStint(EDITOR, 0.0, 20.0, 20.0),)
    t.system_event(UNLOCKED, 101.0)
    run(t, 101.0, 110.0)
    a = t.activity(110.0)
    assert a.current is None  # unknown until the next reading
    see(t, 110.0, BROWSER, POLL)
    run(t, 111.0, 115.0)
    a = t.activity(115.0)
    assert a.current == BROWSER and a.current_since == 110.0
    assert a.current_active_seconds == 5.0
    assert a.switches_last_5_min == 0  # the first app after a lock is not a switch


def test_lock_and_unlock_seen_only_in_samples() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    run(t, 11.0, 40.0, locked=True)
    assert t.activity(40.0).recent == (AppStint(EDITOR, 0.0, 11.0, 10.0),)
    run(t, 41.0, 45.0, locked=False)
    assert t.activity(45.0).current is None
    see(t, 45.0, EDITOR, POLL)
    assert t.activity(45.0).current == EDITOR


def test_lock_event_and_sample_together_close_once() -> None:
    sink = ListSink()
    t = AppTracker(ON, sink)
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    t.system_event(LOCKED, 11.0)
    t.sample(11.0, 0.0, True)
    t.system_event(LOCKED, 12.0)
    assert len(sink.stints) == 1


def test_wake_closes_the_stint_at_the_last_sample_and_the_app_is_unknown() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 30.0)
    # macOS: the monotonic clock stops while asleep, so the wake shows little gap.
    t.system_event(WOKE, 31.0, seconds=3600.0)
    run(t, 31.0, 40.0)
    a = t.activity(40.0)
    assert a.current is None
    assert a.recent == (AppStint(EDITOR, 0.0, 30.0, 30.0),)
    see(t, 40.0, EDITOR, POLL)
    assert t.activity(40.0).switches_last_5_min == 0


def test_a_poll_at_wake_survives_the_first_sample_after_it() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    t.system_event(WOKE, 500.0, seconds=490.0)
    see(t, 500.0, BROWSER, POLL)
    run(t, 501.0, 505.0)
    a = t.activity(505.0)
    assert a.current == BROWSER and a.current_active_seconds == 5.0


def test_a_stall_between_samples_is_treated_like_a_wake() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 20.0)
    run(t, 20.0 + MAX_SAMPLE_GAP + 5.0, 40.0)  # 15 s without a sample
    a = t.activity(40.0)
    assert a.current is None
    assert a.recent == (AppStint(EDITOR, 0.0, 20.0, 20.0),)  # the gap never counts


def test_a_gap_of_exactly_the_limit_is_not_a_stall() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    t.sample(0.0, 0.0, False)
    t.sample(MAX_SAMPLE_GAP, 0.0, False)
    a = t.activity(MAX_SAMPLE_GAP)
    assert a.current == EDITOR and a.current_active_seconds == MAX_SAMPLE_GAP


def test_a_stall_seen_first_by_an_observation() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 20.0)
    see(t, 60.0, BROWSER)  # the queued switch arrives before the next sample
    run(t, 61.0, 63.0)
    a = t.activity(63.0)
    assert a.recent == (AppStint(EDITOR, 0.0, 20.0, 20.0),)
    assert a.current == BROWSER and a.current_since == 60.0
    assert a.current_active_seconds == 3.0
    assert a.switches_last_5_min == 0


def test_an_unlock_seen_in_samples_then_as_an_event_keeps_the_app_read_between() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    t.system_event(LOCKED, 11.0)
    run(t, 11.0, 50.0, locked=True)
    t.sample(51.0, 0.0, False)  # the samples see the unlock first
    see(t, 51.0, BROWSER, POLL)  # and the app is read
    t.system_event(UNLOCKED, 51.5)  # the event arrives late
    run(t, 52.0, 55.0)
    a = t.activity(55.0)
    assert a.current == BROWSER and a.current_since == 51.0
    assert a.switches_last_5_min == 0


def test_an_unlock_event_first_then_the_samples_reads_after_the_event() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    t.system_event(LOCKED, 11.0)
    run(t, 11.0, 50.0, locked=True)
    t.system_event(UNLOCKED, 51.0)
    see(t, 51.0, BROWSER, POLL)  # the integration polls after handling the event
    run(t, 51.0, 55.0)  # the samples then show the unlock too
    assert t.activity(55.0).current == BROWSER


def test_an_unlock_event_long_after_the_samples_saw_one_still_closes() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    t.sample(0.0, 0.0, True)
    t.sample(1.0, 0.0, False)
    see(t, 1.0, BROWSER, POLL)
    run(t, 2.0, 60.0)
    t.system_event(UNLOCKED, 60.0)  # not the unlock at 1 s: a lock was missed
    assert t.activity(60.0).current is None


def test_a_wake_seen_as_a_stall_then_as_an_event_keeps_the_app_read_between() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    t.sample(500.0, 0.0, False)  # the stall: the samples see the wake first
    see(t, 500.0, BROWSER, POLL)
    t.system_event(WOKE, 501.0, seconds=490.0)
    run(t, 501.0, 505.0)
    a = t.activity(505.0)
    assert a.current == BROWSER and a.current_active_seconds == 5.0
    assert a.recent == (AppStint(EDITOR, 0.0, 10.0, 10.0),)


def test_an_unlock_then_a_sleep_then_a_wake_in_another_app_is_no_switch() -> None:
    # The unlock seen in the samples (the app sends no UNLOCKED event) must not
    # be taken for the wake that follows it within MAX_SAMPLE_GAP: macOS stops
    # the monotonic clock while asleep.
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    run(t, 11.0, 50.0, locked=True)
    t.sample(51.0, 0.0, False)  # the samples see the unlock
    see(t, 51.0, EDITOR, POLL)
    run(t, 52.0, 55.0)
    # Asleep within ten seconds of the unlock; the wake brings another app.
    t.system_event(WOKE, 56.0, seconds=3600.0)
    run(t, 56.0, 57.0)
    see(t, 57.0, BROWSER, POLL)
    run(t, 58.0, 60.0)
    a = t.activity(60.0)
    assert a.current == BROWSER
    assert a.switches_last_5_min == 0
    assert a.recent[0] == AppStint(EDITOR, 51.0, 55.0, 4.0)


def test_a_switch_notified_before_the_first_tick_after_a_wake_is_no_switch() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 30.0)
    # Asleep: the monotonic clock stopped, and the switch notification comes
    # before the tick that reports the wake.
    see(t, 30.5, BROWSER)
    t.system_event(WOKE, 31.0, seconds=3600.0)
    run(t, 31.0, 32.0)
    see(t, 32.0, BROWSER, POLL)
    a = t.activity(32.0)
    assert a.switches_last_5_min == 0
    assert a.current == BROWSER
    assert a.recent == (AppStint(EDITOR, 0.0, 30.5, 30.0),)  # ended when the switch came


def test_a_switch_before_a_sleep_still_counts() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    see(t, 10.5, BROWSER)
    run(t, 11.0, 20.0)
    t.system_event(WOKE, 21.0, seconds=3600.0)
    assert t.activity(21.0).switches_last_5_min == 1


def test_moyena_in_front_neither_ends_nor_inflates_the_stint() -> None:
    # The sensor reports nothing while Moyena is in front, so the tracker is
    # told nothing: the editor's stint goes on, and only the samples count.
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    # Moyena clicked at 10 s, input for 5 s, then 20 s without any.
    run(t, 11.0, 15.0)
    run(t, 16.0, 35.0, idle=ACTIVE_BELOW + 1)
    see(t, 35.0, EDITOR)  # back to the editor: the same stint
    run(t, 36.0, 40.0)
    a = t.activity(40.0)
    assert a.current == EDITOR and a.current_since == 0.0
    assert a.current_active_seconds == pytest.approx(20.0)  # ordinary counting only
    assert a.switches_last_5_min == 0 and a.recent == ()
    # From Moyena straight to another app: a switch from the editor, at that time.
    see(t, 41.0, BROWSER)
    a = t.activity(41.0)
    assert a.recent == (AppStint(EDITOR, 0.0, 41.0, 20.0),)
    assert a.switches_last_5_min == 1


def test_other_system_events_are_ignored() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    for kind in (SystemEventKind.APP_PAUSED, SystemEventKind.APP_HIDDEN):
        t.system_event(kind, 1.0)
    assert t.activity(1.0).current == EDITOR


# -- missed activation notifications ---------------------------------------------------


def test_a_poll_showing_another_app_never_extrapolates() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 30.0)
    see(t, 30.0, EDITOR, POLL)  # confirmed at 30 s
    run(t, 31.0, 60.0)  # the switch at about 45 s was missed
    see(t, 60.0, BROWSER, POLL)
    run(t, 61.0, 62.0)
    a = t.activity(62.0)
    assert a.recent == (AppStint(EDITOR, 0.0, 30.0, 30.0),)  # ends where last confirmed
    assert a.current == BROWSER and a.current_since == 60.0  # starts at the poll
    assert a.current_active_seconds == 2.0
    assert a.switches_last_5_min == 1


def test_a_poll_of_the_same_app_confirms_it() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 30.0)
    see(t, 30.0, EDITOR, POLL)
    run(t, 31.0, 40.0)
    see(t, 40.0, BROWSER)  # a real switch: timed exactly
    assert t.activity(40.0).recent == (AppStint(EDITOR, 0.0, 40.0, 40.0),)


def test_a_failed_read_makes_the_app_unknown() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    see(t, 10.0, None)  # an activation, but the new app could not be read
    run(t, 11.0, 20.0)
    a = t.activity(20.0)
    assert a.current is None and a.current_active_seconds == 0.0
    assert a.recent == (AppStint(EDITOR, 0.0, 10.0, 10.0),)
    see(t, 20.0, BROWSER)
    assert t.activity(20.0).switches_last_5_min == 1  # editor -> browser, read late


def test_a_failed_poll_ends_at_the_last_confirmation() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 30.0)
    see(t, 30.0, EDITOR, POLL)
    run(t, 31.0, 60.0)
    see(t, 60.0, None, POLL)
    assert t.activity(60.0).recent == (AppStint(EDITOR, 0.0, 30.0, 30.0),)


def test_an_app_quitting_and_relaunching_is_the_same_app() -> None:
    t = tracker()
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    relaunched = AppIdentity("COM.MICROSOFT.VSCODE", "Code - new", AppCategory.CODE)
    see(t, 10.0, relaunched, POLL)
    a = t.activity(10.0)
    assert a.current == relaunched and a.current_since == 0.0
    assert a.switches_last_5_min == 0


# -- switches --------------------------------------------------------------------------


def test_switches_are_counted_over_five_minutes() -> None:
    t = tracker()
    apps = [EDITOR, BROWSER, CHAT]
    for i in range(10):
        see(t, float(i * 10), apps[i % 3])
    assert t.activity(95.0).switches_last_5_min == 9
    assert t.activity(10.0 + 300.0).switches_last_5_min == 8  # the one at 10 s expired
    assert t.activity(1000.0).switches_last_5_min == 0


def test_private_to_private_is_not_a_switch() -> None:
    t = AppTracker(private("com.one.secret", "com.two.secret"))
    one = AppIdentity("com.one.secret", "One", AppCategory.OTHER)
    two = AppIdentity("com.two.secret", "Two", AppCategory.OTHER)
    see(t, 0.0, EDITOR)
    see(t, 1.0, one)
    see(t, 2.0, two)
    see(t, 3.0, PRIVATE_APP)
    see(t, 4.0, EDITOR)
    assert t.activity(5.0).switches_last_5_min == 0  # editor -> private -> editor


def test_a_private_app_is_neither_a_switch_source_nor_a_target() -> None:
    t = tracker()
    for i in range(40):  # editor and a private app in quick turns
        see(t, float(i), EDITOR if i % 2 == 0 else PRIVATE_APP)
    assert t.activity(40.0).switches_last_5_min == 0
    # Skipped over, not a wall: editor, private, browser is one switch.
    see(t, 41.0, BROWSER)
    assert t.activity(41.0).switches_last_5_min == 1
    see(t, 42.0, PRIVATE_APP)
    see(t, 43.0, BROWSER)
    assert t.activity(43.0).switches_last_5_min == 1


def test_making_the_current_app_private_makes_it_no_switch_source() -> None:
    t = tracker()
    see(t, 0.0, CANARY)
    t.set_settings(private(CANARY.bundle_id))
    see(t, 1.0, EDITOR)
    assert t.activity(1.0).switches_last_5_min == 0


def test_making_an_app_private_after_a_failed_read_forgets_it() -> None:
    t = tracker()
    see(t, 0.0, CANARY)
    run(t, 0.0, 10.0)
    see(t, 10.0, None)  # unknown: the canary is still the app before
    t.set_settings(private(CANARY.bundle_id))
    assert "zzcanary" not in str(vars_of(t)).casefold()
    see(t, 11.0, EDITOR)
    a = t.activity(11.0)
    assert a.switches_last_5_min == 0  # the canary is no switch source any more
    assert a.recent == ()


# -- private apps --------------------------------------------------------------------------


def test_a_private_app_is_never_timed_listed_or_sunk() -> None:
    sink = ListSink()
    t = AppTracker(ON, sink)
    see(t, 0.0, PRIVATE_APP)
    run(t, 0.0, 100.0)
    a = t.activity(100.0)
    assert a.current is PRIVATE_APP
    assert a.current_since is None and a.current_active_seconds == 0.0
    see(t, 100.0, EDITOR)
    run(t, 101.0, 110.0)
    see(t, 110.0, PRIVATE_APP)
    a = t.activity(110.0)
    assert a.recent == (AppStint(EDITOR, 100.0, 110.0, 10.0),)
    assert sink.stints == [AppStint(EDITOR, 100.0, 110.0, 10.0)]


def test_a_private_app_the_sensor_did_not_hide_is_hidden_here() -> None:
    t = AppTracker(private("COM.ZZCANARY.APP"))
    see(t, 0.0, CANARY)
    assert t.activity(0.0).current is PRIVATE_APP


def test_an_app_made_private_later_is_scrubbed() -> None:
    sink = ListSink()
    t = AppTracker(ON, sink)
    see(t, 0.0, CANARY)
    run(t, 0.0, 10.0)
    see(t, 10.0, EDITOR)
    run(t, 11.0, 20.0)
    see(t, 20.0, CANARY)
    run(t, 21.0, 30.0)
    assert len(t.activity(30.0).recent) == 2
    t.set_settings(private(" Com.ZZCanary.App "))
    a = t.activity(30.0)
    assert a.current is PRIVATE_APP
    assert a.current_since is None and a.current_active_seconds == 0.0
    assert a.recent == (AppStint(EDITOR, 10.0, 20.0, 10.0),)
    run(t, 31.0, 40.0)
    see(t, 40.0, BROWSER)
    a = t.activity(40.0)
    assert [s.app for s in a.recent] == [EDITOR]  # the private stint is not kept
    assert all(s.app != CANARY for s in sink.stints[2:])


def test_an_app_no_longer_private_is_tracked_from_the_next_reading() -> None:
    t = AppTracker(private(CANARY.bundle_id))
    see(t, 0.0, CANARY)
    t.set_settings(ON)
    assert t.activity(1.0).current is PRIVATE_APP
    see(t, 2.0, CANARY, POLL)
    assert t.activity(2.0).current == CANARY


# -- disable and clear ------------------------------------------------------------------


def _busy(t: AppTracker) -> None:
    see(t, 0.0, EDITOR)
    run(t, 0.0, 10.0)
    see(t, 10.0, BROWSER)
    run(t, 11.0, 20.0)


def test_disabling_drops_everything_at_once() -> None:
    t = tracker()
    _busy(t)
    t.set_settings(AwarenessSettings(enabled=False))
    a = t.activity(20.0)
    assert a.current is None and a.current_since is None and a.recent == ()
    assert a.switches_last_5_min == 0 and a.current_active_seconds == 0.0
    t.set_settings(ON)
    assert t.activity(21.0).recent == ()
    see(t, 21.0, CHAT, POLL)
    assert t.activity(21.0).switches_last_5_min == 0


def test_clear_drops_everything_at_once() -> None:
    t = tracker()
    _busy(t)
    t.clear()
    assert t.activity(20.0) == AppActivity(20.0, None, None, 0.0, 0, None, None, ())
    assert t.enabled


# -- the sink -----------------------------------------------------------------------------


def test_finished_stints_go_to_the_sink() -> None:
    sink = ListSink()
    t = AppTracker(ON, sink)
    _busy(t)
    see(t, 20.0, CHAT)
    assert sink.stints == [
        AppStint(EDITOR, 0.0, 10.0, 10.0),
        AppStint(BROWSER, 10.0, 20.0, 10.0),
    ]


def test_a_failing_sink_neither_breaks_tracking_nor_logs_the_app(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    t = AppTracker(ON, BrokenSink())
    see(t, 0.0, CANARY)
    run(t, 0.0, 5.0)
    see(t, 5.0, EDITOR)
    assert t.activity(5.0).recent == (AppStint(CANARY, 0.0, 5.0, 5.0),)
    assert "stint sink failed" in caplog.text
    assert "zzcanary" not in caplog.text.casefold()


# -- day rollover and bounds --------------------------------------------------------------


def test_recent_is_emptied_when_the_day_changes() -> None:
    t = tracker()
    _busy(t)
    assert len(t.activity(20.0).recent) == 1
    t.sample(21.0, 0.0, False, today=date(2026, 12, 16))
    a = t.activity(21.0)
    assert a.recent == ()
    assert a.current == BROWSER and a.current_since == 10.0  # the stint goes on
    run(t, 22.0, 30.0, today=date(2026, 12, 16))
    see(t, 30.0, EDITOR)
    assert t.activity(30.0).recent == (AppStint(BROWSER, 10.0, 30.0, 20.0),)


def test_without_a_date_nothing_rolls_over() -> None:
    t = tracker()
    _busy(t)
    t.sample(21.0, 0.0, False)
    assert len(t.activity(21.0).recent) == 1


def test_recent_is_newest_first_and_bounded_without_losing_time() -> None:
    sink = ListSink()
    t = AppTracker(ON, sink)
    apps = [EDITOR, BROWSER, CHAT]
    n = RECENT_MAX + 150
    for i in range(n + 1):
        see(t, float(i), apps[i % 3])
        t.sample(float(i) + 0.5, 0.0, False)
    a = t.activity(float(n))
    assert len(a.recent) == RECENT_MAX
    ends = [s.ended or 0.0 for s in a.recent]
    assert ends == sorted(ends, reverse=True) and ends[0] == float(n)
    assert len(sink.stints) == n
    for app in apps:
        kept = sum(s.active_seconds for s in a.recent if s.app == app)
        sunk = sum(s.active_seconds for s in sink.stints if s.app == app)
        assert kept == pytest.approx(sunk)
    assert min(s.started for s in a.recent) == 0.0


# -- nothing leaks ----------------------------------------------------------------------------


def test_reprs_never_show_the_app() -> None:
    t = tracker()
    see(t, 0.0, CANARY)
    run(t, 0.0, 5.0)
    see(t, 5.0, EDITOR)
    see(t, 6.0, CANARY)
    a = t.activity(6.0)
    stint = a.recent[0]
    obs = ForegroundObservation(1.0, CANARY, SWITCH)
    for thing in (t, a, stint, obs, CANARY, a.current, a.recent):
        for text in (repr(thing), str(thing)):
            assert "zzcanary" not in text.casefold()


def test_debug_logging_never_shows_the_app(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    t = AppTracker(ON, ListSink())
    see(t, 0.0, CANARY)
    run(t, 0.0, 30.0)
    see(t, 30.0, EDITOR, POLL)
    see(t, 31.0, CANARY)
    t.system_event(LOCKED, 32.0)
    t.system_event(UNLOCKED, 40.0)
    see(t, 41.0, CANARY, POLL)
    t.system_event(WOKE, 42.0, 100.0)
    see(t, 43.0, CANARY)
    t.set_settings(private(CANARY.bundle_id))
    t.clear()
    assert "zzcanary" not in caplog.text.casefold()
