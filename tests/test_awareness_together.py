"""The app tracker and the working memory together, on a fake clock.

``Mac`` drives both the way the integration does: an activity sample and a
memory update once a second, an observation on every app activation (and
on the periodic poll), and ``set_settings`` on both on every settings change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pytest

from moyena.awareness.context import WorkingMemory
from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ContextItem,
    ForegroundObservation,
    ForegroundSource,
    Knowledge,
    Moment,
    MomentCandidate,
    StintForget,
)
from moyena.awareness.tracker import AppTracker
from moyena.state.activity import SystemEventKind

MIN = 60.0
DAY = date(2026, 12, 15)

CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.OTHER)
EDITOR = AppIdentity("com.example.editor", "Editor", AppCategory.CODE)
BROWSER = AppIdentity("com.example.browser", "Browser", AppCategory.BROWSER)
MAIL = AppIdentity("com.example.mail", "Mail", AppCategory.MESSAGING)

ON = AwarenessSettings(enabled=True)


def private(*ids: str) -> AwarenessSettings:
    return AwarenessSettings(enabled=True, private_apps=frozenset(ids))


class ListSink:
    def __init__(self) -> None:
        self.stints: list[AppStint] = []
        self.forgotten: list[StintForget] = []

    def record_stint(self, stint: AppStint) -> None:
        self.stints.append(stint)

    def forget(self, scope: StintForget) -> None:
        self.forgotten.append(scope)


class BrokenSink:
    def __init__(self) -> None:
        self.calls = 0  # stints handed over

    def record_stint(self, stint: AppStint) -> None:
        self.calls += 1
        raise RuntimeError(f"cannot keep {stint.app.bundle_id} {stint.app.display_name}")

    def forget(self, scope: StintForget) -> None:
        raise RuntimeError(f"cannot forget {scope!r}")


@dataclass
class Mac:
    """A fake Mac: the sensor's view of the front app, input, lock and sleep."""

    sink: ListSink | BrokenSink = field(default_factory=ListSink)
    t: float = 1000.0
    front: AppIdentity | None = None
    last_input: float = 1000.0
    locked: bool = False
    seen: list[MomentCandidate] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.tracker = AppTracker(ON, self.sink)
        self.memory = WorkingMemory(enabled=True)
        self.private: frozenset[str] = frozenset()

    # -- the sensor ----------------------------------------------------------------

    def _reading(self) -> AppIdentity | None:
        app = self.front
        if app is not None and app.bundle_id.casefold() in self.private:
            return PRIVATE_APP  # the sensor hides a private app before anything sees it
        return app

    def observe(self, source: ForegroundSource = ForegroundSource.SWITCH) -> None:
        self.tracker.observe(ForegroundObservation(self.t, self._reading(), source))

    # -- the integration -------------------------------------------------------------

    def settings(self, settings: AwarenessSettings, *, memory_first: bool = False) -> None:
        self.private = frozenset(b.casefold() for b in settings.private_apps)
        if memory_first:
            self.memory.set_settings(settings, self.t)
            self.tracker.set_settings(settings)
        else:
            self.tracker.set_settings(settings)
            self.memory.set_settings(settings, self.t)

    def tick(self, *, typing: bool = True, poll: bool = False) -> None:
        self.t += 1.0
        if typing and not self.locked:
            self.last_input = self.t
        self.tracker.sample(self.t, self.t - self.last_input, self.locked, today=DAY)
        if poll and not self.locked:
            self.observe(ForegroundSource.POLL)
        self.memory.update(self.tracker.activity(self.t), today=DAY, camera_present=None)
        if not self.locked:
            self.seen += self.memory.moments(self.t)

    def use(self, seconds: float, *, poll_every: int = 0) -> None:
        for i in range(int(seconds)):
            self.tick(poll=poll_every > 0 and (i + 1) % poll_every == 0)

    def idle(self, seconds: float) -> None:
        for _ in range(int(seconds)):
            self.tick(typing=False)

    def switch(self, app: AppIdentity | None, *, notified: bool = True) -> None:
        self.front = app
        self.t += 1.0
        self.last_input = self.t
        if notified:
            self.observe()
        self.tracker.sample(self.t, 0.0, self.locked, today=DAY)
        self.memory.update(self.tracker.activity(self.t), today=DAY, camera_present=None)

    def lock(self, seconds: float) -> None:
        self.tracker.system_event(SystemEventKind.LOCKED, self.t)
        self.locked = True
        self.idle(seconds)
        self.locked = False
        self.tracker.system_event(SystemEventKind.UNLOCKED, self.t)
        self.observe(ForegroundSource.POLL)

    def sleep(self, seconds: float, *, wake_in: AppIdentity | None = None) -> None:
        self.t += seconds
        if wake_in is not None:
            self.front = wake_in
        self.tracker.system_event(SystemEventKind.WOKE, self.t, seconds)
        self.memory.note_wake(self.t)
        self.observe(ForegroundSource.POLL)

    # -- what can be seen ------------------------------------------------------------

    def now(self) -> list[MomentCandidate]:
        return self.memory.moments(self.t)

    def kinds(self) -> set[Moment]:
        return {c.moment for c in self.now()}

    def panel(self) -> dict[str, tuple[Knowledge, str]]:
        return {i.key: (i.knowledge, i.label) for i in self.memory.snapshot(self.t).items}

    def text(self) -> str:
        """Everything either part holds or shows, except the settings themselves."""
        hidden = {"_settings", "_private"}
        parts = [
            repr({k: v for k, v in vars(self.tracker).items() if k not in hidden}),
            repr({k: v for k, v in vars(self.memory).items() if k not in hidden}),
            _labels(self.memory.snapshot(self.t).items),
        ]
        for c in self.now():
            parts.append(_labels(c.facts))
            if c.app is not None:
                parts.append(c.app.display_name + c.app.bundle_id)
        return "\n".join(parts)

    def sunk(self) -> list[AppStint]:
        return self.sink.stints if isinstance(self.sink, ListSink) else []


def _labels(items: tuple[ContextItem, ...]) -> str:
    return "\n".join(i.label for i in items)


def mac(app: AppIdentity = EDITOR, sink: ListSink | BrokenSink | None = None) -> Mac:
    m = Mac(sink=sink or ListSink())
    m.switch(app)
    return m


def no_canary(m: Mac) -> None:
    assert "zzcanary" not in m.text().casefold()


# -- An app marked private later (finding 9) --------------------------------------------


@pytest.mark.parametrize("memory_first", [False, True])
def test_an_app_marked_private_while_in_front_is_never_named_again(memory_first: bool) -> None:
    m = mac(CANARY)
    m.use(33 * MIN)
    assert "ZZCANARY App" in m.panel()["front"][1]  # really known before
    sunk_before = len(m.sunk())
    m.settings(private(CANARY.bundle_id), memory_first=memory_first)
    assert m.panel()["front"] == (Knowledge.UNKNOWN, "Front app: unknown")
    no_canary(m)
    m.use(2 * MIN)  # the next updates: not a switch, not recorded, not sunk
    no_canary(m)
    # The stretch in progress is handed over once, as time of no app, so that
    # a sink that had counted it can take it out of its totals.
    handed = m.sunk()[sunk_before:]
    assert [(s.app, s.active_seconds) for s in handed] == [(PRIVATE_APP, 33.0 * MIN)]
    assert "zzcanary" not in repr(handed).casefold()
    assert "left_app" not in m.panel() and m.panel()["switches"][1].endswith(": 0")
    m.idle(4 * MIN)
    assert m.now() == []  # nothing while a private app is in front
    m.switch(BROWSER)
    m.use(1)
    no_canary(m)
    assert not any("Before the switch" in label for _, label in m.panel().values())
    assert all(s.app != CANARY for s in m.sunk())
    assert m.kinds().isdisjoint({Moment.LONG_STRETCH, Moment.RETURN_TO_APP})
    assert m.panel()["switches"][1].endswith(": 0")  # private to browser is no switch


@pytest.mark.parametrize("memory_first", [False, True])
def test_an_app_left_and_then_marked_private_is_not_offered(memory_first: bool) -> None:
    m = mac(CANARY)
    m.use(58 * MIN)
    m.switch(BROWSER)
    long = next(c for c in m.now() if c.moment is Moment.LONG_STRETCH)
    assert long.app == CANARY  # about to be offered with its name
    m.settings(private(CANARY.bundle_id), memory_first=memory_first)
    assert m.now() == []  # before any update
    no_canary(m)
    m.use(11 * MIN)
    m.switch(CANARY)  # now private: no return, no name
    m.use(MIN)
    m.switch(BROWSER)
    no_canary(m)
    assert all(c.app != CANARY for c in m.seen if c.at > long.at)
    assert [s.app for s in m.sunk()].count(CANARY) == 1  # sunk before it was private only


def test_a_failing_sink_never_reaches_the_memory_update() -> None:
    sink = BrokenSink()
    m = mac(CANARY, sink)
    m.use(5 * MIN)
    m.switch(EDITOR)  # the tracker's sink fails here: caught and logged there
    assert sink.calls == 1
    m.settings(private(CANARY.bundle_id))
    m.switch(CANARY)
    m.use(MIN)
    m.switch(EDITOR)  # a private stint never reaches the sink
    assert sink.calls == 2  # the editor's stint only
    no_canary(m)


# -- Private apps are neither switch source nor target ----------------------------------


def test_moving_in_and_out_of_a_private_app_is_never_hopping_around() -> None:
    m = mac(EDITOR)
    m.settings(private(CANARY.bundle_id))
    for _ in range(12):
        m.use(10)
        m.switch(CANARY)
        m.use(10)
        m.switch(EDITOR)
    assert m.panel()["switches"] == (Knowledge.OBSERVED, "App switches in the last 5 minutes: 0")
    assert Moment.FREQUENT_SWITCHING not in {c.moment for c in m.seen}


# -- The tracker's figures, not separate timing ---------------------------------------


def test_after_a_missed_switch_the_memory_keeps_the_trackers_figures() -> None:
    m = mac(EDITOR)
    m.use(10 * MIN)
    m.switch(MAIL)
    m.use(2)
    m.switch(EDITOR)
    m.use(30, poll_every=30)  # confirmed by a poll
    m.switch(BROWSER, notified=False)  # the activation notification is missed
    m.use(10 * MIN, poll_every=30)
    m.switch(EDITOR)
    m.use(1)
    tracker_total = sum(s.active_seconds for s in m.tracker.activity(m.t).recent if s.app == EDITOR)
    current = m.tracker.activity(m.t).current_active_seconds
    shown = m.panel()["app_today"][1]
    assert shown == f"In it today: about {int((tracker_total + current) // 60)} min (estimated)"


# -- Lock, sleep and unknown time -------------------------------------------------------


@pytest.mark.parametrize("clock_stopped", [True, False])
def test_waking_up_in_another_app_is_not_a_switch(clock_stopped: bool) -> None:
    # On macOS the monotonic clock stops in sleep: the wake shows almost no gap.
    m = mac(EDITOR)
    m.use(51 * MIN)
    m.sleep(2.0 if clock_stopped else 8 * 3600, wake_in=MAIL)
    m.use(1)
    assert m.tracker.activity(m.t).switches_last_5_min == 0
    assert Moment.LONG_STRETCH not in m.kinds()
    assert "left_app" not in m.panel()


def test_only_known_time_counts_as_time_in_other_apps() -> None:
    m = mac(EDITOR)
    m.use(5 * MIN)
    m.switch(MAIL)
    m.use(5 * MIN)
    m.lock(60 * MIN)
    m.switch(EDITOR)
    assert Moment.RETURN_TO_APP not in m.kinds()
    m.settings(private(CANARY.bundle_id))
    m.use(5 * MIN)
    m.switch(CANARY)
    m.use(25 * MIN)
    m.switch(EDITOR)
    assert Moment.RETURN_TO_APP not in m.kinds()
    assert not any("other apps" in label for _, label in m.panel().values())
    m.use(6 * MIN)
    m.switch(BROWSER)
    m.use(16 * MIN)
    m.switch(CANARY)
    m.use(20 * MIN)
    m.switch(EDITOR)
    ret = next(c for c in m.now() if c.moment is Moment.RETURN_TO_APP)
    back = next(f.label for f in ret.facts if f.key == "back_in_app")
    assert back == "Back in Editor after 16 min in other apps"
