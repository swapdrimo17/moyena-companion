"""What the independent deletion and privacy review found, each as a rule.

The service, the writer thread, the tracker and the recorders are the real
ones; the file lives in the test's ``tmp_path``.
"""

from __future__ import annotations

import threading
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
from moyena.character.interactions import InteractionKind
from moyena.dialogue.catalogue import CATALOGUE
from moyena.dialogue.feedback import REPLIES_FOR, FeedbackRecord, Reply, silencers_for
from moyena.memory import forgetting as fg
from moyena.memory import service as sv
from moyena.memory import vocab
from moyena.memory import writer as wr
from moyena.memory.activity import SittingRecorder, StintRecorder
from moyena.memory.answers import AnswerRecorder, PreferenceRecorder
from moyena.memory.clock import WallAnchor, memory_day
from moyena.memory.contract import (
    AnswerRecorded,
    AppUsageQuery,
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetLegacyCounts,
    ForgetRange,
    ForgetRecentChoices,
    ForgetRecord,
    ForgetScope,
    HourDelta,
    MemoryEvent,
    MemorySettings,
    MemoryState,
    NullMemory,
    PreferenceKey,
    PrivateTime,
    QueryResult,
)
from moyena.memory.gate import MemoryGate
from moyena.memory.recall import RecallGate, RecallSnapshot, request_recall
from moyena.state.schema import Topic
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


# -- 4. A topic the camera decides and its plain twin leave the same rows ----------------

# The kind of bubble each shared topic belongs to, and the policy's episode
# key of each of the two topics under it.
TWIN_KIND = {
    "greet": InteractionKind.GREET,
    "break": InteractionKind.SUGGEST_BREAK,
    "chat": InteractionKind.CONVERSATION,
}
TWIN_EPISODE = {
    Topic.GREET_RETURN: "greet",
    Topic.GREET_RESUMED: "greet",
    Topic.BREAK_FATIGUE: "fatigue",
    Topic.BREAK_SESSION: "session",
    Topic.CHAT_PRESENT: "conversation",
    Topic.CHAT_PLAIN: "conversation",
}
Stored = tuple[str, str, str, str | None, str]


class Kept(NullMemory):
    """A port that is on and keeps what the gate lets through."""

    def __init__(self) -> None:
        self.gate = MemoryGate(ALL_ON)
        self.gate.consented = True
        self.events: list[AnswerRecorded] = []

    @property
    def state(self) -> MemoryState:
        return MemoryState.ON

    def submit(self, event: MemoryEvent) -> None:
        admitted = self.gate.admit(event)
        if isinstance(admitted, AnswerRecorded):
            self.events.append(admitted)

    def stored(self) -> set[Stored]:
        return {(e.topic, e.reply, e.kind, e.moment, e.started_by) for e in self.events}


def _answer_recorder(port: Kept, episodes: dict[int, str]) -> AnswerRecorder:
    return AnswerRecorder(
        port,
        wall=lambda: float(NOON),
        utc_offset_min=lambda: OFFSET,
        mode=lambda: "balanced",
        apps_on=lambda: False,
        front_app=lambda: None,
        sitting=lambda: None,
        policy_version=1,
        episode=episodes.get,
    )


def _offered(topic: Topic) -> set[Reply]:
    """Every answer some line of ``topic`` can offer: the line lists it, or
    the policy puts a lasting silencer in the place of its way out, and a
    bubble of that kind may offer it."""
    allowed = REPLIES_FOR[TWIN_KIND[vocab.storable_topic(topic)]]
    listed = {reply for line in CATALOGUE[topic] for reply in line.replies}
    return (listed | set(silencers_for(topic) if listed else ())) & allowed


def _stored_from(topic: Topic) -> set[Stored]:
    """What can be stored of a bubble on ``topic``: every answer it can
    offer, clicked, through the real recorder and the real gate."""
    port = Kept()
    episodes: dict[int, str] = {}
    recorder = _answer_recorder(port, episodes)
    kind = TWIN_KIND[vocab.storable_topic(topic)]
    for request_id, reply in enumerate(sorted(_offered(topic), key=lambda r: r.value), start=1):
        episodes[request_id] = TWIN_EPISODE[topic]
        recorder.record(FeedbackRecord(1.0, request_id, kind, topic.value, reply))
    return port.stored()


def _twins() -> dict[str, list[Topic]]:
    twins: dict[str, list[Topic]] = {}
    for topic, plain in vocab._PLAIN_TOPIC.items():
        twins.setdefault(plain, []).append(topic)
    return twins


def test_every_shared_topic_has_two_topics_a_kind_and_a_list_of_answers() -> None:
    twins = _twins()
    assert set(twins) == vocab.PLAIN_TOPICS == set(TWIN_KIND) == set(vocab.SHARED_TOPIC_REPLIES)
    assert all(len(pair) == 2 for pair in twins.values())
    assert set(TWIN_EPISODE) == set(vocab._PLAIN_TOPIC)


@pytest.mark.parametrize("plain", sorted(vocab.PLAIN_TOPICS))
def test_nothing_stored_under_a_shared_topic_is_reachable_from_only_one_of_its_twins(
    plain: str,
) -> None:
    """Every (topic, reply, kind, moment, started_by) that can be stored
    under a shared name can come from either topic that shares it."""
    first, second = _twins()[plain]
    from_first, from_second = _stored_from(first), _stored_from(second)
    assert from_first == from_second
    assert all(row[0] == plain for row in from_first)
    # The closed list is exactly what both offer: nothing one-sided is in
    # it, and nothing both offer is lost.
    both = {reply.value for reply in _offered(first) & _offered(second)}
    assert vocab.SHARED_TOPIC_REPLIES[plain] == both
    assert {row[1] for row in from_first} == both


def test_the_answer_only_the_camera_s_chat_topic_offers_is_the_one_left_out() -> None:
    only_present = _offered(Topic.CHAT_PRESENT) - _offered(Topic.CHAT_PLAIN)
    assert only_present == {Reply.REMIND_IN_A_BIT}  # what the review found
    assert _offered(Topic.CHAT_PLAIN) <= _offered(Topic.CHAT_PRESENT)
    gate = MemoryGate(ALL_ON)
    gate.consented = True
    kind = InteractionKind.CONVERSATION.value
    assert gate.admit(mr.answer(kind=kind, topic="chat", started_by="user", reply="so_so"))
    one_sided = mr.answer(kind=kind, topic="chat", started_by="user", reply="remind_in_a_bit")
    assert gate.admit(one_sided) is None
    assert gate.rejections["not_in_vocabulary"] == 1
    # Under a topic of its own the same answer is stored as before.
    own = mr.answer(kind=kind, topic="chat_stretch", started_by="user", reply="remind_in_a_bit")
    assert gate.admit(own) == own


def test_the_follow_up_to_an_answer_that_was_left_out_is_left_out_too() -> None:
    """Otherwise a follow-up with nothing before it would say what was left
    out. Of that conversation the file holds what an unanswered bubble
    leaves: nothing."""
    port = Kept()
    recorder = _answer_recorder(port, {})
    talk, context = InteractionKind.CONVERSATION, InteractionKind.CONTEXT
    again, fine = Reply.REMIND_IN_A_BIT, Reply.GOING_WELL
    recorder.record(FeedbackRecord(1.0, 1, talk, Topic.CHAT_PRESENT.value, again))
    recorder.record(FeedbackRecord(2.0, 2, context, Topic.FOLLOW_UP.value, again))  # asked again
    recorder.record(FeedbackRecord(3.0, 3, context, Topic.FOLLOW_UP.value, fine))
    assert port.events == [] and recorder.left_out == 3 and recorder.refused == 0
    # The next conversation is stored as ever, follow-up and thread included.
    recorder.record(FeedbackRecord(4.0, 4, talk, Topic.CHAT_STRETCH.value, again))
    recorder.record(FeedbackRecord(5.0, 5, context, Topic.FOLLOW_UP.value, fine))
    assert [(e.topic, e.reply, e.started_by) for e in port.events] == [
        ("chat_stretch", "remind_in_a_bit", "user"),
        ("follow_up", "going_well", "follow_up"),
    ]
    assert port.events[0].thread_id == port.events[1].thread_id != 0
    # And a follow-up named by the bubble it follows is left out the same way.
    recorder.record(FeedbackRecord(6.0, 6, talk, Topic.CHAT_PRESENT.value, again))
    follow_up = FeedbackRecord(7.0, 7, context, Topic.FOLLOW_UP.value, fine)
    assert recorder.answered(follow_up, started_by="follow_up", follows=6) is False
    assert len(port.events) == 2


# -- 5. A kept file is looked after at launch while memory is off -------------------------

OFF = MemorySettings(enabled=False)


def _memory_threads() -> int:
    return sum(1 for thread in threading.enumerate() if thread.name == wr.THREAD_NAME)


def test_an_app_made_private_while_memory_was_off_leaves_the_kept_file_at_launch(
    tmp_path: Path,
) -> None:
    with running(tmp_path) as rig:
        rig.service.submit(mr.sitting(1, NOON, 1800))
        rig.service.submit(mr.stint(mr.X, NOON, 900, sitting_key=1))
        rig.service.submit(mr.stint(mr.Y, NOON + 900, 900, sitting_key=1))
        rig.flush()
        assert mr.count(rig.file, "app") == 2
    rig = Rig(tmp_path, OFF, private=(mr.X,)).start()  # relaunched: off, the app now private
    try:
        assert rig.service.state is MemoryState.PAUSED
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(mr.Y,)]
        assert rows(rig.file, "SELECT active_s FROM sitting") == [(900,)]
        assert rig.service._writer is None and _memory_threads() == 0  # it stopped again
    finally:
        rig.close()
    assert mr.X.encode() not in mr.profile_bytes(tmp_path)


def test_a_kept_file_is_purged_at_launch_while_memory_is_off(tmp_path: Path) -> None:
    long_ago = NOON - 200 * mr.DAY_S  # answers are kept 180 days
    with running(tmp_path) as rig:
        rig.service.submit(mr.answer(long_ago))
        rig.service.submit(mr.answer(NOON - mr.DAY_S))
        rig.settle()
        assert mr.count(rig.file, "interaction") == 2
    rig = Rig(tmp_path, OFF).start()
    try:
        assert rows(rig.file, "SELECT at FROM interaction") == [(NOON - mr.DAY_S,)]
        assert rig.service._writer is None and _memory_threads() == 0
        assert rig.service.state is MemoryState.PAUSED
    finally:
        rig.close()


def test_the_private_list_changing_while_memory_is_off_sweeps_the_kept_file(
    tmp_path: Path,
) -> None:
    with running(tmp_path) as rig:
        rig.service.submit(mr.stint(mr.X, NOON, 900))
        rig.service.submit(mr.stint(mr.Y, NOON + 900, 900))
        rig.flush()
    rig = Rig(tmp_path, OFF).start()
    try:
        assert mr.count(rig.file, "app") == 2
        rig.service.sync_private_apps((mr.X,))
        rig.settle()
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(mr.Y,)]
        assert rig.service._writer is None and _memory_threads() == 0
    finally:
        rig.close()


def test_memory_off_and_no_file_starts_no_thread_and_makes_no_folder(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    rig = Rig(folder, OFF).start()
    try:
        assert rig.service.state is MemoryState.OFF
        assert rig.service._writer is None and _memory_threads() == 0
        assert rig.poster.posted == 0 and not folder.exists()
    finally:
        rig.close()


# -- 6. A delete leaves no pointer to what it deleted -------------------------------------


def _two_days_of_apps(rig: Rig) -> None:
    """X on both days, Y today only."""
    rig.service.submit(mr.stint(mr.X, YESTERDAY_NOON, 900))
    rig.service.submit(mr.stint(mr.X, NOON - 600, 300))
    rig.service.submit(mr.stint(mr.Y, NOON - 300, 200))
    rig.flush()
    assert rows(rig.file, "SELECT bundle_id, first_day, last_day FROM app ORDER BY 1") == [
        (mr.Y, DAY, DAY),
        (mr.X, YESTERDAY, DAY),
    ]


@pytest.mark.parametrize("how", ["day", "range", "records"])
def test_after_a_day_is_deleted_no_app_row_still_names_it(tmp_path: Path, how: str) -> None:
    with running(tmp_path) as rig:
        _two_days_of_apps(rig)
        if how == "day":
            assert rig.forget(ForgetDay(DAY)) is True
        elif how == "range":
            assert rig.forget(ForgetRange(NOON - 3600, NOON)) is True
        else:
            today = rows(rig.file, "SELECT stint_id FROM app_stint WHERE day = ?", (DAY,))
            for (stint_id,) in today:
                assert isinstance(stint_id, int)
                assert rig.forget(ForgetRecord("app_stint", stint_id)) is True
        # The app that was used on both days ends on the day that is left;
        # the app that had only the deleted day has no row at all.
        assert rows(rig.file, "SELECT bundle_id, first_day, last_day FROM app") == [
            (mr.X, YESTERDAY, YESTERDAY)
        ]
        if how != "records":  # deleting records one by one keeps the day's own, app-less row
            assert DAY.encode() not in repr(mr.everything(rig.file)).encode()
        named = "SELECT COUNT(*) FROM {} WHERE day = ?"
        for table in ("app_stint", "day_app", "hour_app"):
            assert rows(rig.file, named.format(table), (DAY,)) == [(0,)]


def test_after_the_first_day_is_deleted_the_app_starts_on_the_next(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        _two_days_of_apps(rig)
        assert rig.forget(ForgetDay(YESTERDAY)) is True
        assert rows(rig.file, "SELECT bundle_id, first_day, last_day FROM app ORDER BY 1") == [
            (mr.Y, DAY, DAY),
            (mr.X, DAY, DAY),
        ]


def test_an_app_kept_only_by_a_preference_is_dated_by_it_and_goes_with_it(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        rig.service.submit(mr.stint(mr.X, NOON - 600, 300))
        rig.service.submit(mr.preference(YESTERDAY_NOON, topic=None, bundle_id=mr.X))
        rig.flush()
        assert rig.forget(ForgetDay(DAY)) is True
        assert rows(rig.file, "SELECT bundle_id, first_day, last_day FROM app") == [
            (mr.X, YESTERDAY, YESTERDAY)
        ]
        (pref_id,) = rows(rig.file, "SELECT pref_id FROM preference")[0]
        assert isinstance(pref_id, int)
        assert rig.forget(ForgetDay(YESTERDAY)) is True  # its history goes; the preference stays
        assert mr.count(rig.file, "app") == 1
        assert rig.forget(ForgetRecord("preference", pref_id)) is True
        assert mr.count(rig.file, "app") == 0  # no data and no preference: no row


def test_a_purge_moves_an_app_s_first_day_to_what_is_left(tmp_path: Path) -> None:
    short = MemorySettings(
        enabled=True, apps=True, retain_activity_days=30, retain_summaries_days=30
    )
    long_ago = NOON - 40 * mr.DAY_S
    with running(tmp_path, short) as rig:
        rig.service.submit(mr.stint(mr.X, long_ago, 300))
        rig.service.submit(mr.stint(mr.X, NOON - 600, 300))
        rig.service.submit(mr.stint(mr.Y, long_ago, 300))
        rig.flush()
        assert rows(rig.file, "SELECT first_day FROM app WHERE bundle_id = ?", (mr.X,)) != [(DAY,)]
        rig.service.tick(rig.clock.now, 0.0)  # at launch: summarise and purge
        rig.settle()
        assert rows(rig.file, "SELECT bundle_id, first_day, last_day FROM app") == [
            (mr.X, DAY, DAY)
        ]


def test_forgetting_the_recent_choices_removes_the_preferences_stated_then(
    tmp_path: Path,
) -> None:
    """A preference stated in the range is a change of that range, and its
    row says to the second when it was stated."""
    old = NOON - 10 * mr.DAY_S
    with running(tmp_path) as rig:
        service = rig.service
        service.submit(mr.preference(old, value="less", topic="break"))
        service.submit(mr.preference(NOON - 50, value="never", topic="chat"))
        service.submit(mr.answer(NOON - 40))
        service.submit(mr.answer(old))
        rig.settle()
        assert len(service.stated_preferences) == 2
        assert rig.forget(ForgetRecentChoices(7)) is True
        assert rows(rig.file, "SELECT topic, value, stated_at FROM preference") == [
            ("break", "less", old)
        ]
        assert rows(rig.file, "SELECT at FROM preference_event") == [(old,)]
        assert rows(rig.file, "SELECT at FROM interaction") == [(old,)]
        assert {key.topic: value for key, value in service.stated_preferences.items()} == {
            "break": "less"
        }
        assert str(NOON - 50) not in repr(mr.everything(rig.file))
    with running(tmp_path) as again:  # and it is not in force at the next launch either
        again.settle()
        assert [key.topic for key in again.service.stated_preferences] == ["break"]


def test_a_preference_stated_before_the_recent_choices_were_forgotten_is_not_written_after(
    tmp_path: Path,
) -> None:
    rules = fg.Rules()
    tombstone = fg.tombstone_for(ForgetRecentChoices(7), 5, NOON)
    assert tombstone is not None
    rules.add(tombstone)
    recent = mr.preference(NOON - 50)
    assert rules.apply(recent, 4).event is None  # stated in the range, still on its way
    earlier = mr.preference(NOON - 10 * mr.DAY_S)
    assert rules.apply(earlier, 4) == fg.Verdict(earlier)
    after = mr.preference(NOON + 5)
    assert rules.apply(after, 6) == fg.Verdict(after)  # stated after the forget: kept
    # A day or a range still leaves what was stated in force, without its history.
    day = fg.Rules()
    day_rule = fg.tombstone_for(ForgetDay(DAY), 5, NOON)
    assert day_rule is not None
    day.add(day_rule)
    assert day.apply(recent, 4) == fg.Verdict(recent, history=False)

    # A preference that is in force and not on disk yet goes at once.
    hook = Hook()
    with running(tmp_path, step=hook) as rig:
        service = rig.service
        hook.fail["group_before_commit"] = 1_000_000  # the file takes nothing
        service.submit(mr.preference(NOON - 50, value="never", topic="chat"))
        rig.settle()
        assert len(service.stated_preferences) == 1
        service.forget(ForgetRecentChoices(7))
        assert len(service.stated_preferences) == 0


# -- 7. A preference stated while the file is failing is kept -----------------------------


def _preference_recorder(rig: Rig) -> PreferenceRecorder:
    return PreferenceRecorder(rig.service, lambda: float(NOON + 30), lambda: OFFSET)


def test_a_preference_stated_through_the_recorder_while_the_file_fails_is_kept(
    tmp_path: Path,
) -> None:
    hook = Hook()
    with running(tmp_path, step=hook) as rig:
        service = rig.service
        prefs = _preference_recorder(rig)
        hook.kill_at = "group_before_commit"
        service.submit(mr.answer(NOON))  # the memory thread dies on it
        rig.settle()
        rig.poster.until(lambda: _memory_threads() == 0)
        rig.poster.pump()
        assert service.state is MemoryState.PAUSED and service.keeps_preferences

        assert prefs.state("topic", "frequency", "never", "reply", topic=Topic.CHAT_PLAIN) is True
        key = PreferenceKey("topic", "frequency", "chat")
        assert service.stated_preferences == {key: "never"}  # in force at once, from RAM
        assert mr.count(rig.file, "preference") == 0

        service.tick(float(NOON), time.monotonic() + sv.RETRY_MAX_S + 1)  # tried again
        rig.settle()
        assert rows(rig.file, "SELECT topic, value FROM preference") == [("chat", "never")]
        assert service.stated_preferences == {key: "never"} and prefs.refused == 0


@pytest.mark.parametrize("how", ["off", "answers_off", "not_agreed", "never_on"])
def test_a_preference_stated_while_memory_is_off_by_choice_is_still_not_kept(
    tmp_path: Path, how: str
) -> None:
    if how == "never_on":
        rig = Rig(tmp_path, OFF).start()
    elif how == "not_agreed":
        rig = Rig(tmp_path, ALL_ON).start()
    else:
        with running(tmp_path) as first:  # a file is kept: the state is PAUSED, by choice
            first.service.submit(mr.answer(NOON))
            first.settle()
        rig = Rig(tmp_path, ALL_ON).start()
        rig.settle()
        rig.service.set_settings(OFF if how == "off" else replace(ALL_ON, answers=False))
        rig.settle()
    try:
        service = rig.service
        assert not service.keeps_preferences
        prefs = _preference_recorder(rig)
        assert prefs.state("topic", "frequency", "never", "reply", topic=Topic.CHAT_PLAIN) is False
        assert prefs.state("global", "frequency", "less", "menu") is False
        assert len(service.stated_preferences) == 0 and prefs.refused == 0
        rig.settle()
        if rig.file.exists():
            assert mr.count(rig.file, "preference") == 0
            assert mr.count(rig.file, "preference_event") == 0
    finally:
        rig.close()


# -- 8. Forgetting an app by its record leaves a rule behind, as by its name --------------


def _app_id(rig: Rig, bundle_id: str) -> int:
    found = rows(rig.file, "SELECT app_id FROM app WHERE bundle_id = ?", (bundle_id,))[0][0]
    assert isinstance(found, int)
    return found


def test_a_stint_on_its_way_does_not_bring_back_an_app_forgotten_by_its_record(
    tmp_path: Path,
) -> None:
    with running(tmp_path) as rig, running(tmp_path / "by_name") as named:
        for one in (rig, named):
            one.service.submit(mr.sitting(1, NOON - 3600, 1800))
            one.service.submit(mr.stint(mr.X, NOON - 3600, 300))
            one.service.submit(mr.stint(mr.Y, NOON - 3000, 200))
            one.flush()
            one.service.submit(mr.stint(mr.X, NOON - 2000, 400))  # waits for the next flush
            one.service.submit(mr.stint(mr.Y, NOON - 1500, 100))
        assert rig.forget(ForgetRecord("app", _app_id(rig, mr.X))) is True
        assert named.forget(ForgetApp(mr.X)) is True
        for one in (rig, named):
            one.flush()
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(mr.Y,)]
        assert mr.X.encode() not in mr.profile_bytes(rig.folder)
        # Every total is what forgetting the app by its name leaves.
        assert mr.everything(rig.file, without=("meta",)) == mr.everything(
            named.file, without=("meta",)
        )
        # A stint after the forget is a new use of the app, and is kept.
        rig.service.submit(mr.stint(mr.X, NOON + 60, 30))
        rig.flush()
        assert rows(rig.file, "SELECT bundle_id FROM app ORDER BY 1") == [(mr.Y,), (mr.X,)]


def test_a_preference_not_yet_saved_goes_with_an_app_forgotten_by_its_record(
    tmp_path: Path,
) -> None:
    hook = Hook()
    with running(tmp_path, step=hook) as rig:
        service = rig.service
        service.submit(mr.stint(mr.X, NOON - 3600, 300))
        rig.flush()
        hook.fail["group_before_commit"] = 1  # the preference stays in RAM, unsaved
        service.submit(mr.preference(NOON, topic=None, bundle_id=mr.X))
        rig.settle()
        assert len(service.stated_preferences) == 1 and mr.count(rig.file, "preference") == 0
        assert rig.forget(ForgetRecord("app", _app_id(rig, mr.X))) is True
        assert len(service.stated_preferences) == 0
        service.tick(float(NOON), time.monotonic() + sv.RETRY_MAX_S + 1)  # nothing to try again
        rig.settle()
        assert mr.count(rig.file, "preference") == 0 and mr.count(rig.file, "app") == 0


def test_a_record_of_another_table_or_of_no_app_leaves_no_rule(tmp_path: Path) -> None:
    with running(tmp_path) as rig:
        rig.service.submit(mr.stint(mr.X, NOON - 3600, 300))
        rig.flush()
        (stint_id,) = rows(rig.file, "SELECT stint_id FROM app_stint")[0]
        assert isinstance(stint_id, int)
        rig.service.submit(mr.stint(mr.X, NOON - 2000, 400))
        assert rig.forget(ForgetRecord("app_stint", stint_id)) is True
        assert rig.forget(ForgetRecord("app", 999)) is True  # no such app: nothing to forget
        rig.flush()
        assert rows(rig.file, "SELECT active_s FROM app_stint") == [(400,)]


# -- The second review: hours from before a sitting, withdrawn consent, cut app time ----


def test_a_deleted_day_does_not_return_with_the_next_days_sitting(tmp_path: Path) -> None:
    """A sitting that opens on the next day carries the seconds observed
    before it. Its update is still queued when the day is deleted."""
    start = fg.day_start(DAY, OFFSET) + mr.DAY_S + 600
    late = HourDelta(DAY, 3, 0, 900)
    update = mr.sitting(1, start, 1200, hours=(late, *mr.hours_of(start, 1200, 1200)))
    with running(tmp_path / "m", ALL_ON, clock=mr.Clock(start + 1200)) as rig:
        rig.service.submit(update)
        assert rig.forget(ForgetDay(DAY))
        rig.flush()
        assert mr.count(rig.file, "day_hour", "day = ?", (DAY,)) == 0
        assert mr.count(rig.file, "day_summary", "day = ?", (DAY,)) == 0
        assert rows(rig.file, "SELECT SUM(active_s) FROM day_hour") == [(1200,)]
        assert rows(rig.file, "SELECT active_s FROM sitting") == [(1200,)]


@pytest.mark.parametrize("whole_day", [True, False])
def test_the_open_sitting_drops_waiting_hours_of_a_day_it_does_not_touch(whole_day: bool) -> None:
    class Port(NullMemory):
        @property
        def state(self) -> MemoryState:
            return MemoryState.ON

    recorder = SittingRecorder(Port(), WallAnchor(), utc_offset_min=lambda: OFFSET)
    start = fg.day_start(DAY, OFFSET) + mr.DAY_S + 600
    recorder._open = True
    recorder._from_at, recorder._from_offset = start, OFFSET
    recorder._from_day = memory_day(start, OFFSET)
    recorder._offset = OFFSET
    recorder._pending = {(DAY, 3): [0, 900], (recorder._from_day, 4): [60, 60]}
    low = fg.day_start(DAY, OFFSET)
    scope = ForgetDay(DAY) if whole_day else ForgetRange(low, low + mr.DAY_S - 1)
    recorder.on_forget(scope)
    assert recorder._open
    assert list(recorder._pending) == [(recorder._from_day, 4)]


def test_an_edited_config_does_not_bring_back_an_agreement_that_ended(tmp_path: Path) -> None:
    folder = tmp_path / "m"
    with running(folder) as rig:
        rig.service.set_settings(MemorySettings())
        rig.settle()
    edited = Rig(folder, ALL_ON).start()  # enabled = true, written by hand
    try:
        assert edited.service.needs_consent and edited.service.state is not MemoryState.ON
        edited.service.submit(mr.answer(NOON))
        edited.settle()
        assert mr.count(edited.file, "interaction") == 0
    finally:
        edited.close()


def test_an_agreement_left_by_a_kill_ends_at_the_next_launch_with_memory_off(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "m"
    with running(folder):
        pass  # quit with memory on; the setting was turned off, then a kill
    Rig(folder, MemorySettings()).start().close()
    edited = Rig(folder, ALL_ON).start()
    try:
        assert edited.service.needs_consent
    finally:
        edited.close()


def test_cutting_a_sitting_at_a_deleted_day_cuts_its_app_time_too(tmp_path: Path) -> None:
    midnight = fg.day_start(DAY, OFFSET) + mr.DAY_S  # where the next memory day starts
    start = midnight - 1200
    with running(tmp_path / "m", ALL_ON, clock=mr.Clock(midnight + 1200)) as rig:
        rig.service.submit(mr.sitting(1, start, 2400))
        rig.service.submit(mr.stint(EDITOR.bundle_id, start, 2400, sitting_key=1))
        rig.flush()
        assert rows(rig.file, "SELECT active_s FROM sitting_app") == [(2400,)]
        assert rig.forget(ForgetDay(memory_day(midnight, OFFSET)))
        assert rows(rig.file, "SELECT active_s FROM sitting") == [(1200,)]
        assert rows(rig.file, "SELECT active_s FROM sitting_app") == [(1200,)]


def test_deleting_a_private_app_says_done_only_when_the_sweep_worked(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "m", step=hook) as rig:
        rig.service.submit(mr.stint(SECRET_ID, NOON, 600))
        rig.flush()
        hook.fail["delete_executed"] = 9
        rig.service.sync_private_apps((SECRET_ID,))
        assert not rig.forget(ForgetApp(SECRET_ID))
        hook.fail.clear()
        assert rig.forget(ForgetApp(SECRET_ID))
        assert mr.count(rig.file, "app") == 0
