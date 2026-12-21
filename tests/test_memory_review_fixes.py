"""What the independent deletion and privacy review found, each as a rule.

The service, the writer thread, the tracker and the recorders are the real
ones; the file lives in the test's ``tmp_path``.
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest

from moyena.awareness.model import (
    PRIVATE_APP,
    AppCategory,
    AppIdentity,
    AppStint,
    AwarenessSettings,
    ForegroundObservation,
    ForegroundSource,
    StintForget,
)
from moyena.awareness.tracker import AppTracker
from moyena.awareness.webapps import canonical_bundle_id
from moyena.memory import forgetting as fg
from moyena.memory import writer as wr
from moyena.memory.activity import SittingRecorder, StintRecorder
from moyena.memory.clock import WallAnchor
from moyena.memory.contract import (
    AppUsageQuery,
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetLegacyCounts,
    ForgetRecord,
    ForgetScope,
    MemorySettings,
    NullMemory,
    PrivateTime,
    QueryResult,
)
from moyena.memory.gate import MemoryGate
from moyena.memory.recall import RecallGate, RecallSnapshot, request_recall
from tests import memory_rig as mr
from tests.memory_rig import ALL_ON, DAY, NOON, OFFSET, Hook, Rig, at, rows, running

SECRET = AppIdentity.create("com.example.Xcanary", "Secret", AppCategory.OTHER)
EDITOR = AppIdentity.create("com.example.editor", "Editor", AppCategory.CODE)
SECRET_ID = "com.example.xcanary"
APPS_OFF = MemorySettings(enabled=True, answers=True, activity=True, apps=False)


# -- 1. An app made private while its stint is open ------------------------------------


class Desk:
    """A Mac at work: the real tracker and recorders on a real service, fed
    one sample a second on clocks the test moves."""

    def __init__(self, rig: Rig, *, apps: bool = True, private: frozenset[str] = frozenset()):
        self.rig = rig
        self.service = rig.service
        self.t = 0
        anchor = WallAnchor()
        self.sitting = SittingRecorder(self.service, anchor, utc_offset_min=lambda: OFFSET)
        self.service.add_forget_listener(self.sitting.on_forget)
        self.stints = StintRecorder(
            self.service,
            anchor,
            utc_offset_min=lambda: OFFSET,
            apps_on=lambda: apps,
            sitting=self.sitting.open_sitting,
            canonical=canonical_bundle_id,
            forget_sitting=self.sitting.forget,
            sitting_at=self.sitting.sitting_key_at,
        )
        self.tracker = AppTracker(
            AwarenessSettings(enabled=True, private_apps=private), sink=self.stints
        )

    def front(self, app: AppIdentity) -> None:
        self.tracker.observe(ForegroundObservation(1000.0 + self.t, app, ForegroundSource.SWITCH))

    def work(self, seconds: int) -> None:
        for _ in range(seconds):
            self.t += 1
            mono, wall = 1000.0 + self.t, float(NOON + self.t)
            self.rig.clock.now = wall
            self.tracker.sample(mono, 1.0, False)
            front = self.tracker.activity(mono).current
            self.sitting.sample(
                mono,
                wall,
                idle_seconds=1.0,
                locked=False,
                awake_event=None,
                private_in_front=front is None or front.is_private,
                awareness_on=True,
                activity_on=True,
            )
            if self.t % 300 == 0:
                self.flush()

    def flush(self) -> None:
        self.sitting.flush()
        self.service.flush()

    def make_private(self) -> None:
        """As the app does it: memory first, then the tracker."""
        listed = frozenset({SECRET.bundle_id})
        self.service.sync_private_apps(tuple(listed))
        self.tracker.set_settings(AwarenessSettings(enabled=True, private_apps=listed))

    def quit(self) -> None:
        self.sitting.suspend("quit")
        self.tracker.suspend(1000.0 + self.t)
        self.rig.flush()


def _totals(file: Path) -> dict[str, object]:
    """Every stored figure that holds time, and every app the file names."""
    return {
        "sittings": rows(file, "SELECT active_s FROM sitting ORDER BY started_at"),
        "hours": rows(file, "SELECT day, hour, active_s FROM day_hour ORDER BY 1, 2"),
        "days": rows(file, "SELECT day, active_s FROM day_summary ORDER BY 1"),
        "apps": rows(file, "SELECT bundle_id FROM app ORDER BY 1"),
        "app_hours": rows(file, "SELECT day, hour, active_s FROM hour_app ORDER BY 1, 2"),
        "app_sittings": rows(file, "SELECT active_s, stints FROM sitting_app ORDER BY 1"),
        "app_days": rows(file, "SELECT day, active_s, stints FROM day_app ORDER BY 1"),
        "stints": rows(file, "SELECT active_s FROM app_stint ORDER BY started_at"),
    }


def _private_from_the_start(folder: Path, settings: MemorySettings) -> dict[str, object]:
    """Ten minutes in the editor, twenty-five in an app that was private all
    along, then the editor again."""
    with running(folder, settings) as rig:
        desk = Desk(rig, apps=settings.apps, private=frozenset({SECRET.bundle_id}))
        desk.front(EDITOR)
        desk.work(600)
        desk.front(SECRET)
        desk.work(1510)
        desk.front(EDITOR)
        desk.work(290)
        desk.quit()
        return _totals(rig.file)


def _made_private_while_in_front(folder: Path, settings: MemorySettings) -> dict[str, object]:
    with running(folder, settings) as rig:
        desk = Desk(rig, apps=settings.apps)
        desk.front(EDITOR)
        desk.work(600)
        desk.front(SECRET)
        desk.work(1500)  # one stint, still open
        desk.make_private()
        desk.front(PRIVATE_APP)  # what the sensor reports for it from now on
        desk.work(10)
        desk.front(EDITOR)
        desk.work(290)
        desk.quit()
        totals = _totals(rig.file)
    assert SECRET_ID.encode() not in mr.profile_bytes(folder)
    return totals


@pytest.mark.parametrize("settings", [ALL_ON, APPS_OFF], ids=["apps_on", "apps_off"])
def test_an_app_made_private_while_in_front_leaves_what_a_private_period_would(
    tmp_path: Path, settings: MemorySettings
) -> None:
    reference = _private_from_the_start(tmp_path / "a", settings)
    assert reference["sittings"] == [(599,), (289,)]
    assert _made_private_while_in_front(tmp_path / "b", settings) == reference


@pytest.mark.parametrize("where", ["queued", "mid_flush", "stored"])
def test_an_app_made_private_after_its_stint_ended_leaves_none_of_its_time(
    tmp_path: Path, where: str
) -> None:
    """Wherever the finished stint is when the app is made private (waiting
    in the queue, in a batch the writer holds, or in the file), every total
    is what the editor's time alone adds up to."""
    hook = Hook()
    with running(tmp_path, ALL_ON, step=hook) as rig:
        desk = Desk(rig)
        desk.front(EDITOR)
        desk.work(600)
        desk.front(SECRET)
        desk.work(1500)
        desk.front(EDITOR)  # the stint ends and is handed over
        desk.work(5)
        if where == "stored":
            desk.flush()
            rig.settle()
            assert mr.count(rig.file, "app", "bundle_id = ?", (SECRET_ID,)) == 1
        elif where == "mid_flush":
            hook.hold("batch_held")
            desk.flush()
            assert hook.held.wait(mr.WAIT_S)
        else:
            writer = rig.service._writer
            assert writer is not None and writer.lanes.observation_count() >= 1
        desk.make_private()
        hook.release()
        desk.work(295)
        desk.quit()
        totals = _totals(rig.file)
    assert totals["apps"] == [("com.example.editor",)]
    assert totals["sittings"] == [(899,)]  # 2,399 seconds counted, 1,500 of them the app's
    assert totals["hours"] == [(DAY, 12, 899)]
    assert totals["app_hours"] == [(DAY, 12, 899)]  # the editor's
    assert totals["app_sittings"] == [(899, 2)]
    assert SECRET_ID.encode() not in mr.profile_bytes(tmp_path)


def test_the_tracker_hands_over_the_open_stint_of_a_newly_private_app_without_the_app() -> None:
    seen: list[AppStint] = []

    class Sink:
        def record_stint(self, stint: AppStint) -> None:
            seen.append(stint)

        def forget(self, scope: StintForget) -> None:
            return None

    tracker = AppTracker(AwarenessSettings(enabled=True), sink=Sink())
    tracker.observe(ForegroundObservation(10.0, SECRET, ForegroundSource.SWITCH))
    for second in range(10, 71):
        tracker.sample(float(second), 1.0, False)
    tracker.set_settings(
        AwarenessSettings(enabled=True, private_apps=frozenset({SECRET.bundle_id}))
    )
    assert seen == [AppStint(app=PRIVATE_APP, started=10.0, ended=70.0, active_seconds=60.0)]
    activity = tracker.activity(70.0)
    assert activity.current is PRIVATE_APP and activity.recent == ()
    assert activity.current_active_seconds == 0.0
    # Said once: the same list again hands nothing over.
    tracker.set_settings(
        AwarenessSettings(enabled=True, private_apps=frozenset({SECRET.bundle_id}))
    )
    assert len(seen) == 1


def test_a_private_app_that_was_never_timed_hands_nothing_over() -> None:
    seen: list[AppStint] = []

    class Sink:
        def record_stint(self, stint: AppStint) -> None:
            seen.append(stint)

        def forget(self, scope: StintForget) -> None:
            return None

    listed = AwarenessSettings(enabled=True, private_apps=frozenset({SECRET.bundle_id}))
    tracker = AppTracker(listed, sink=Sink())
    tracker.observe(ForegroundObservation(10.0, SECRET, ForegroundSource.SWITCH))
    for second in range(10, 71):
        tracker.sample(float(second), 1.0, False)
    tracker.set_settings(listed)
    tracker.observe(ForegroundObservation(71.0, EDITOR, ForegroundSource.SWITCH))
    assert seen == []


def test_private_time_names_no_app_and_passes_a_full_file_but_not_activity_turned_off() -> None:
    event = PrivateTime(at(NOON, 300), 250, 1)
    assert not hasattr(event, "bundle_id")
    gate = MemoryGate(ALL_ON)
    gate.consented = True
    gate.full = True  # no more observations: time that must leave still does
    assert gate.admit(event) == event
    assert gate.admit(mr.sitting(1)) is None
    off = MemoryGate(MemorySettings(enabled=True, activity=False, apps=True))
    off.consented = True
    assert off.admit(event) is None  # no sitting and no hour holds that time


def test_private_time_is_not_taken_out_of_what_a_delete_already_removed() -> None:
    """A delete that came first removed the totals of its range: only the
    part of the stretch outside it is still there to be taken out."""
    rules = fg.Rules()
    tombstone = fg.tombstone_for(ForgetDay(DAY), 5, NOON + 600)
    assert tombstone is not None
    rules.add(tombstone)
    stretch = PrivateTime(at(NOON, 900), 900, 1)
    assert rules.apply(stretch, 4).event is None  # submitted before the delete
    assert rules.apply(stretch, 6).event == PrivateTime(at(NOON + 600, 300), 300, 1)
    off = fg.Rules()
    off.add(fg.Tombstone(5, NOON + 600, fg.CATEGORY, category=Category.ACTIVITY))
    assert off.apply(stretch, 4).event is None
    answers = fg.Rules()
    answers.add(fg.Tombstone(5, NOON + 600, fg.CATEGORY, category=Category.ANSWERS))
    assert answers.apply(stretch, 4).event == stretch


# -- 2. "Delete reply counts" reaches the counts that were brought along ---------------

COUNTS = (("break", "accepted", 3), ("chat", "declined", 2))


def _bring_counts_along(rig: Rig) -> None:
    done: list[bool] = []
    rig.service.import_legacy_counts(COUNTS, done.append)
    rig.poster.until(lambda: bool(done))
    assert done == [True]
    assert mr.count(rig.file, "legacy_reply_count") == 2


def test_forgetting_the_legacy_counts_removes_them_and_nothing_else(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        _bring_counts_along(rig)
        rig.service.submit(mr.answer())
        rig.service.submit(mr.preference())
        rig.settle()
        assert rig.forget(ForgetLegacyCounts()) is True
        assert mr.table(rig.file, "legacy_reply_count") == []
        assert mr.count(rig.file, "interaction") == 1
        assert mr.count(rig.file, "preference") == 1
        assert len(rig.service.stated_preferences) == 1
        assert not (tmp_path / fg.MARKER_NAME).exists()
        # They do not come back: the import happens once.
        again: list[bool] = []
        rig.service.import_legacy_counts(COUNTS, again.append)
        rig.poster.until(lambda: bool(again))
        assert mr.table(rig.file, "legacy_reply_count") == []


@pytest.mark.parametrize(
    "scope", [ForgetEverything(), ForgetCategory(Category.ANSWERS)], ids=["everything", "answers"]
)
def test_the_wider_deletes_remove_the_legacy_counts_too(tmp_path: Path, scope: ForgetScope) -> None:
    with running(tmp_path) as rig:
        _bring_counts_along(rig)
        assert rig.forget(scope) is True
        if rig.file.exists():
            assert mr.table(rig.file, "legacy_reply_count") == []
        else:
            assert isinstance(scope, ForgetEverything)


def test_the_legacy_counts_of_a_kept_file_are_deleted_while_memory_is_off(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        _bring_counts_along(rig)
    with running(tmp_path, MemorySettings(enabled=False)) as rig:
        assert rig.forget(ForgetLegacyCounts()) is True
        rig.settle()
        assert rig.service._writer is None  # started for the delete, then gone
        assert mr.table(rig.file, "legacy_reply_count") == []


def test_an_import_asked_for_before_the_delete_cannot_bring_the_counts_back(
    tmp_path: Path,
) -> None:
    with running(tmp_path) as rig:
        service = rig.service
        writer = service._writer
        assert writer is not None
        asked_at = service._seq  # an import that was asked for now...
        assert rig.forget(ForgetLegacyCounts()) is True
        # ...and reaches the writer only after the delete.
        writer.lanes.put_control(wr.Legacy(COUNTS, 0, asked_at), always=True)
        rig.settle()
        assert mr.table(rig.file, "legacy_reply_count") == []
        assert mr.rows(rig.file, "SELECT COUNT(*) FROM meta WHERE key = 'legacy_import'") == [(0,)]


def test_the_rule_for_the_legacy_counts_touches_no_event() -> None:
    rules = fg.Rules()
    tombstone = fg.tombstone_for(ForgetLegacyCounts(), 5, NOON)
    assert tombstone is not None and tombstone.kind == fg.LEGACY
    rules.add(tombstone)
    assert rules.forgot_legacy(4) and not rules.forgot_legacy(5) and not rules.forgot_legacy(6)
    for event in (mr.answer(), mr.preference(), mr.setting(), mr.sitting(1), mr.stint()):
        assert rules.apply(event, 4) == fg.Verdict(event)
    totals = fg.totals_of(mr.stint())
    assert rules.apply_totals(totals, 4) == (totals, ())
    for wider in (
        fg.Tombstone(5, NOON, fg.EVERYTHING),
        fg.Tombstone(5, NOON, fg.CATEGORY, category=Category.ANSWERS),
    ):
        other = fg.Rules()
        other.add(wider)
        assert other.forgot_legacy(4)
    apps = fg.Rules()
    apps.add(fg.Tombstone(5, NOON, fg.CATEGORY, category=Category.APPS))
    assert not apps.forgot_legacy(4)


def test_the_order_for_the_legacy_counts_survives_the_marker(tmp_path: Path) -> None:
    order = fg.order_for(ForgetLegacyCounts(), NOON, OFFSET)
    assert order == fg.Order(fg.LEGACY)
    marker = fg.Marker(tmp_path)
    marker.add(order)
    assert fg.Marker(tmp_path).pending() == (order,)


def test_a_delete_of_the_legacy_counts_cut_short_by_a_kill_is_finished_at_the_next_open(
    tmp_path: Path,
) -> None:
    hook = Hook()
    rig = Rig(tmp_path, step=hook).start().consent()
    _bring_counts_along(rig)
    hook.kill_at = "marker_written"
    done: list[bool] = []
    rig.service.forget(ForgetLegacyCounts(), done.append)
    rig.settle()
    rig.close()
    assert done in ([], [False])  # never confirmed
    assert mr.count(rig.file, "legacy_reply_count") == 2
    with running(tmp_path) as again:
        again.settle()
        assert mr.table(again.file, "legacy_reply_count") == []


def test_memory_that_is_off_has_no_legacy_counts_to_forget() -> None:
    done: list[bool] = []
    NullMemory().forget(ForgetLegacyCounts(), done.append)
    assert done == [True]


# -- 3. An answer read before a forget is void after it ----------------------------------

YESTERDAY_NOON = NOON - mr.DAY_S
YESTERDAY = "2026-12-15"


def _stored_days(rig: Rig) -> None:
    service = rig.service
    service.submit(mr.sitting(1, YESTERDAY_NOON, 1800, active=1500))
    service.submit(mr.stint(mr.X, YESTERDAY_NOON, 900, sitting_key=1))
    service.submit(mr.stint(mr.X, NOON - 600, 300))
    service.submit(mr.stint(mr.Y, NOON - 300, 200))
    rig.flush()
    service.tick(rig.clock.now, 0.0)  # the day closes: yesterday gets its summary
    rig.settle()


def _answer_waits(rig: Rig) -> None:
    """The memory thread has read and answered; nothing was delivered yet."""
    deadline = time.monotonic() + mr.WAIT_S
    while rig.poster._calls.empty():
        assert time.monotonic() < deadline
        time.sleep(0.002)


def test_a_recall_read_before_a_day_was_deleted_carries_nothing_of_it(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        _stored_days(rig)
        fresh: list[RecallSnapshot] = []
        request_recall(rig.service, fresh.append, yesterday=YESTERDAY, deadline_s=5.0)
        rig.poster.until(lambda: bool(fresh))
        assert fresh[0].yesterday is not None and fresh[0].last_sitting_ended_at is not None

        gate = RecallGate(rig.service, launched_at=0.0)
        got: list[RecallSnapshot] = []
        request_recall(rig.service, got.append, yesterday=YESTERDAY, deadline_s=5.0)
        _answer_waits(rig)
        done: list[bool] = []
        rig.service.forget(ForgetDay(YESTERDAY), done.append)  # the user deletes yesterday
        rig.poster.until(lambda: bool(done and got))
        assert done == [True]
        assert got[0].yesterday is None and got[0].last_sitting_ended_at is None
        gate.accept(got[0])
        held = gate.snapshot
        assert held is None or (held.yesterday is None and held.last_sitting_ended_at is None)


@pytest.mark.parametrize("how", ["forget_app", "forget_record", "made_private", "category_off"])
def test_a_page_read_before_any_forget_is_delivered_as_not_available(
    tmp_path: Path, how: str
) -> None:
    with running(tmp_path) as rig:
        _stored_days(rig)
        service = rig.service
        out: list[QueryResult] = []
        service.query(AppUsageQuery(since_day="2000-01-01"), out.append, deadline_s=5.0)
        _answer_waits(rig)
        if how == "forget_app":
            service.forget(ForgetApp(mr.X))
        elif how == "forget_record":
            service.forget(ForgetRecord("interaction", 1))  # nothing to do with the page
        elif how == "made_private":
            service.sync_private_apps((mr.X,))
        else:
            service.set_settings(replace(service.settings, apps=False))
        rig.poster.until(lambda: bool(out))
        assert out[0].ok is False and out[0].rows == ()
        rig.settle()
        # Asked after the forget, the answer is good again.
        again = rig.ask(AppUsageQuery(since_day="2000-01-01"))
        assert again.ok is True
        if how in ("forget_app", "made_private"):
            assert mr.X not in repr(again.rows) and mr.Y in repr(again.rows)


def test_a_forget_issued_while_an_answer_waits_to_be_delivered_voids_it(tmp_path: Path) -> None:
    """The answer passes two hops on the caller's thread. A forget between
    them is still a forget after the read."""
    with running(tmp_path) as rig:
        _stored_days(rig)
        service = rig.service
        out: list[QueryResult] = []
        service.query(AppUsageQuery(since_day="2000-01-01"), out.append, deadline_s=5.0)
        _answer_waits(rig)
        rig.poster._calls.get_nowait()()  # the report is taken in; the result is posted on
        assert out == []
        service.forget(ForgetApp(mr.X))
        rig.poster.until(lambda: bool(out))
        assert out[0].ok is False and out[0].rows == ()


def test_an_answer_no_forget_touched_is_delivered_as_it_was_read(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        _stored_days(rig)
        result = rig.ask(AppUsageQuery(since_day="2000-01-01"))
        assert result.ok is True and len(result.rows) >= 2
