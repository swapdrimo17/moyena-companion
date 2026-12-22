"""The memory service as the app holds it: off means nothing, consent makes
the file, every answer has the shape its reader expects, what the user
stated is in force whatever the file does, and no log line names an app.

Every test runs the real service and the real memory thread on a real
SQLite file in ``tmp_path``.
"""

from __future__ import annotations

import logging
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from moyena.awareness import webapps
from moyena.memory import forgetting as fg
from moyena.memory import gate as gt
from moyena.memory import recall, retrieval
from moyena.memory import service as sv
from moyena.memory import store as st
from moyena.memory import writer as wr
from moyena.memory.contract import (
    AppUsageQuery,
    Category,
    CountsQuery,
    DaySummaryQuery,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetScope,
    MemoryPort,
    MemorySettings,
    MemoryState,
    PreferenceKey,
    PreferencesQuery,
    QueryResult,
    RecallQuery,
    RecentAnswersQuery,
    TablePageQuery,
)
from tests.memory_rig import (
    ALL_ON,
    DAY,
    DAY_S,
    NOON,
    OFFSET,
    TABLES,
    Clock,
    Hook,
    Killed,
    Rig,
    X,
    Y,
    answer,
    at,
    count,
    preference,
    profile_bytes,
    rows,
    running,
    setting,
    sitting,
    stint,
)
from tests.test_memory_forgetting import LATER, YESTERDAY, fill
from tests.test_memory_store import APPROVED, PLAN, comparable, events_of

OFF = MemorySettings(enabled=False, answers=True, activity=True, apps=True)
BREAK = PreferenceKey("topic", "frequency", "break")
ROOT = Path(__file__).resolve().parents[1]


class Mono:
    """The monotonic clock, which a test can push ahead."""

    def __init__(self) -> None:
        self.skew = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.skew


def memory_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == wr.THREAD_NAME and t.is_alive()]


def until_no_thread(rig: Rig) -> None:
    rig.poster.until(lambda: not memory_threads())
    rig.poster.pump()


def stored(folder: Path) -> Rig:
    """A folder with a file that holds the user's agreement and three days
    of everything; the service that wrote it is closed again."""
    with running(folder, ALL_ON, clock=Clock(LATER)) as rig:
        fill(rig)
    return rig


# -- 1: off means nothing -------------------------------------------------------------------

_NOTHING = """
import sys, threading
from pathlib import Path
from moyena.memory.clock import Span, memory_day
from moyena.memory.contract import (
    AnswerRecorded, CountsQuery, ForgetApp, ForgetDay, ForgetEverything, MemorySettings,
    MemoryState, PreferenceStated, RecallQuery, SettingChanged, SittingUpdate, StintFinished,
)
from moyena.memory.service import MemoryService

root, enabled = Path(sys.argv[1]), sys.argv[2] == "on"
folder = root / "memory"
settings = MemorySettings(enabled=enabled, answers=True, activity=True, apps=True)
posted = []
service = MemoryService(
    folder, settings=settings, post=posted.append, private_apps=["com.example.private"]
)
service.start()
when = 1797440400
span = Span(when, when + 60, -300, memory_day(when, -300))
service.submit(AnswerRecorded(span, 7, "suggest_break", "break", "moyena", "take_break",
                              "balanced", 1))
service.submit(StintFinished(span, "com.example.editor", "code", 60))
service.submit(SittingUpdate(span, 1, 60, "return", "idle"))
service.submit(SettingChanged(span, "interaction_mode", "quiet", "menu"))
service.submit(PreferenceStated(span, "topic", "frequency", "never", "reply", topic="break"))
results, done = [], []
service.query(CountsQuery(), results.append)
service.query(RecallQuery(), results.append)
service.forget(ForgetDay("2026-12-16"), done.append)
service.forget(ForgetApp("com.example.editor"), done.append)
service.export(root / "out.json", done.append)
service.import_legacy_counts([("break", "accepted", 1)], done.append)
service.sync_private_apps(["com.example.other"])
service.hold_open()
service.release()
service.set_settings(MemorySettings(enabled=enabled, answers=True, activity=False, apps=True))
service.set_settings(settings)
service.tick(float(when), 1.0)
service.tick(float(when) + 400, 401.0)
service.flush()
service.forget(ForgetEverything(), done.append)
while posted:
    posted.pop(0)()
assert service.state is MemoryState.OFF, service.state
assert service.needs_consent is enabled
assert not service.stated_preferences and service.preferences_loaded
assert [r.ok for r in results] == [False, False] and not any(r.rows for r in results)
assert done == [True, True, False, False, True], done
assert service._writer is None and service._previous is None  # no queue, no thread
assert not folder.exists() and list(root.iterdir()) == [], list(root.iterdir())
assert "sqlite3" not in sys.modules and "_sqlite3" not in sys.modules
assert "moyena.memory.store" not in sys.modules
assert threading.active_count() == 1, threading.enumerate()
service.close()
assert threading.active_count() == 1 and "sqlite3" not in sys.modules
print("nothing happened")
"""


@pytest.mark.parametrize("enabled", ["off", "on"])
def test_with_memory_off_or_not_agreed_to_nothing_happens_at_all(
    tmp_path: Path, enabled: str
) -> None:
    """No file, no thread, no queue, and SQLite is not even imported: in a
    process of its own, so that no other test has brought it in."""
    ran = subprocess.run(
        [sys.executable, "-c", _NOTHING, str(tmp_path), enabled],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=ROOT,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr[-3000:]
    assert ran.stdout.strip() == "nothing happened"
    assert list(tmp_path.iterdir()) == []


def test_importing_the_package_brings_in_neither_sqlite_nor_the_store() -> None:
    code = (
        "import sys, moyena.memory, moyena.memory.service, moyena.memory.writer, "
        "moyena.memory.gate, moyena.memory.forgetting, moyena.memory.export\n"
        "assert 'sqlite3' not in sys.modules and 'moyena.memory.store' not in sys.modules\n"
        "assert not any(name.startswith(('PySide6', 'cv2', 'mediapipe')) for name in sys.modules)\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert ran.returncode == 0, ran.stderr[-3000:]


def test_with_memory_off_a_running_app_has_no_thread_and_makes_no_file(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "memory", OFF).start()
    try:
        fill_events(rig)
        rig.service.tick(float(NOON), 1.0)
        rig.flush()
        assert rig.service.state is MemoryState.OFF and not rig.service.needs_consent
        assert not memory_threads() and rig.service._writer is None
        assert not rig.folder.exists()
        assert rig.service.stats()["refused"] == 5 and rig.service.stats()["commits"] == 0
        assert rig.service.notices() == ()
    finally:
        rig.close()


def fill_events(rig: Rig) -> None:
    """One event of every kind."""
    for event in (
        sitting(1, NOON, 600),
        stint(Y, NOON, 300, sitting_key=1),
        answer(NOON + 60, sitting_key=1, bundle_id=Y, app_category="code"),
        setting(NOON + 90),
        preference(NOON + 120),
    ):
        rig.service.submit(event)


# -- Consent ------------------------------------------------------------------------------


def test_turned_on_without_the_users_agreement_nothing_is_made(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "memory", ALL_ON).start()
    try:
        assert rig.service.state is MemoryState.OFF and rig.service.needs_consent
        assert rig.service.notices() == (sv.NOTICE_CONSENT,)
        fill_events(rig)
        rig.flush()
        assert not rig.folder.exists() and not memory_threads()
        assert not rig.service.stated_preferences  # refused at the gate: not agreed to
    finally:
        rig.close()


def test_agreeing_makes_the_folder_and_the_file_for_the_user_alone(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "memory", ALL_ON).start()
    try:
        rig.consent(answers=True, activity=False, apps=True)
        assert stat.S_IMODE(rig.folder.stat().st_mode) == 0o700
        assert stat.S_IMODE(rig.file.stat().st_mode) == 0o600
        assert rig.service.file_path == rig.file
        assert not rig.service.needs_consent and rig.service.notices() == ()
        assert rig.service.settings == replace(ALL_ON, activity=False)
        agreed = rows(rig.file, "SELECT value FROM meta WHERE key = 'consent_version'")
        assert agreed == [(str(sv.CONSENT_VERSION),)]
        fill_events(rig)
        rig.flush()
        assert count(rig.file, "interaction") == 1 and count(rig.file, "preference") == 1
        assert count(rig.file, "sitting") == 0  # activity was not agreed to
    finally:
        rig.close()


def test_agreement_lives_in_the_file_so_the_settings_alone_cannot_give_it(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    store = st.Store.open(folder, now=NOON)  # a file nobody agreed to
    store.close()
    rig = Rig(folder, ALL_ON)
    try:
        rig.service.start()
        assert rig.service.state is MemoryState.PAUSED and not rig.service.needs_consent
        rig.settle()
        assert rig.service.state is MemoryState.PAUSED and rig.service.needs_consent
        fill_events(rig)
        rig.flush()
        assert count(rig.file, "interaction") == 0 and not rig.service.stated_preferences
        until_no_thread(rig)  # nothing to do: the thread that looked is gone again
        rig.consent()
        fill_events(rig)
        rig.flush()
        assert count(rig.file, "interaction") == 1
    finally:
        rig.close()


def test_turning_memory_off_keeps_the_file_and_ends_the_agreement(
    tmp_path: Path,
) -> None:
    with running(tmp_path / "memory") as rig:
        rig.service.submit(preference(NOON))
        rig.service.submit(answer(NOON))
        rig.settle()
        generation = rig.service.generation
        rig.service.set_settings(OFF)
        assert rig.service.state is MemoryState.PAUSED
        assert rig.service.generation == generation + 1
        assert not rig.service.stated_preferences and rig.service.preferences_loaded
        until_no_thread(rig)
        rig.service.submit(answer(NOON + 60, thread_id=8))
        rig.settle()
        assert count(rig.file, "interaction") == 1 and not memory_threads()

        rig.service.set_settings(ALL_ON)  # as an edited config.toml would
        rig.settle()
        assert rig.service.state is not MemoryState.ON and rig.service.needs_consent
        assert not rig.service.stated_preferences
        rig.service.submit(answer(NOON + 90, thread_id=9))
        rig.settle()
        assert count(rig.file, "interaction") == 1
        rig.consent()  # as the menu does
        assert rig.service.preferences_loaded
        assert rig.service.stated_preferences == {BREAK: "never"}


# -- 9 (A2): what the user stated is in force, whatever the file does ----------------------


def test_a_stated_preference_is_in_force_before_submit_returns(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(preference(NOON, "never"))
        assert rig.service.stated_preferences == {BREAK: "never"}  # nothing was pumped
        assert hook.held.wait(10)
        assert count(rig.file, "preference") == 0  # the file has not heard of it yet
        view = rig.service.stated_preferences
        rig.service.submit(preference(NOON + 5, "less"))
        assert view[BREAK] == "less"  # the same live view
        hook.release()
        rig.settle()
        assert rows(rig.file, "SELECT value FROM preference") == [("less",)]
        assert rig.service.notices() == ()


def test_a_preference_survives_a_write_that_fails_and_is_tried_again(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.fail["group_before_commit"] = 1
        rig.service.submit(preference(NOON, "never"))
        rig.settle()
        assert count(rig.file, "preference") == 0
        assert rig.service.stated_preferences == {BREAK: "never"}
        assert sv.NOTICE_PREFERENCES_UNSAVED in rig.service.notices()
        assert rig.service.state is MemoryState.ON

        rig.service.tick(float(NOON), time.monotonic())  # too early to try again
        rig.settle()
        assert count(rig.file, "preference") == 0
        rig.service.tick(float(NOON), time.monotonic() + sv.RETRY_FIRST_S + 1)
        rig.settle()
        assert rows(rig.file, "SELECT topic, value FROM preference") == [("break", "never")]
        assert rig.service.notices() == () and rig.service.stated_preferences == {BREAK: "never"}


def test_a_slow_write_delays_neither_the_caller_nor_the_preference(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.sleep["group_before_commit"] = 0.4
        started = time.perf_counter()
        rig.service.submit(preference(NOON, "never"))
        took = time.perf_counter() - started
        assert rig.service.stated_preferences == {BREAK: "never"}
        assert took < 0.1
        assert count(rig.file, "preference") == 0
        rig.settle()
        assert count(rig.file, "preference") == 1


def test_a_preference_stated_while_the_control_lane_is_full_is_in_force_and_saved_later(
    tmp_path: Path,
) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON, thread_id=1))
        assert hook.held.wait(10)
        for n in range(wr.CONTROL_CAP):
            rig.service.submit(answer(NOON + 60 + n, thread_id=100 + n))
        rig.service.submit(preference(NOON + 500, "never"))  # the lane takes no more
        assert rig.service.stated_preferences == {BREAK: "never"}
        assert sv.NOTICE_PREFERENCES_UNSAVED in rig.service.notices()
        rig.service.submit(answer(NOON + 600, thread_id=999))  # dropped, and counted
        assert rig.service.stats()["dropped"] == 1
        hook.release()
        rig.settle()
        assert count(rig.file, "preference") == 0 and count(rig.file, "interaction") == 65
        rig.service.tick(float(NOON), time.monotonic() + sv.RETRY_FIRST_S + 1)
        rig.settle()
        assert count(rig.file, "preference") == 1 and rig.service.notices() == ()


def test_a_query_that_times_out_costs_no_preference(tmp_path: Path) -> None:
    hook, mono = Hook(), Mono()
    with running(tmp_path / "memory", step=hook, monotonic=mono) as rig:
        rig.service.submit(preference(NOON, "never"))
        rig.settle()
        hook.hold("group_before_commit")
        rig.service.submit(answer(NOON))
        assert hook.held.wait(10)
        got: list[QueryResult] = []
        rig.service.query(PreferencesQuery(), got.append, deadline_s=0.05)
        rig.service.tick(float(NOON), mono())
        rig.poster.pump()
        assert got == []  # within its time: still waited for
        mono.skew += 0.05 + sv.ASK_GRACE_S + 0.5
        rig.service.tick(float(NOON), mono())
        rig.poster.pump()
        assert got == [QueryResult(rig.service.generation, ok=False)]
        assert rig.service.stated_preferences == {BREAK: "never"}
        assert rig.service.preferences_loaded and rig.service.state is MemoryState.ON
        hook.release()
        rig.settle()
        assert len(got) == 1  # the late answer of the writer is not delivered as a second


def test_after_a_restart_the_preferences_are_held_back_until_they_are_loaded(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "memory"
    with running(folder) as rig:
        rig.service.submit(preference(NOON, "never"))
        rig.service.submit(preference(NOON + 1, "less", topic=None))
        rig.service.submit(preference(NOON + 2, "more", topic=None, bundle_id=Y))
        rig.settle()
    again = Rig(folder, ALL_ON)
    try:
        again.service.start()
        # Nothing was pumped: the file's answer has not arrived.
        assert not again.service.preferences_loaded and not again.service.stated_preferences
        assert again.service.state is MemoryState.PAUSED and not again.service.needs_consent
        again.service.submit(preference(NOON + 3, "more"))  # refused: memory is not on yet
        again.settle()
        assert again.service.preferences_loaded and again.service.state is MemoryState.ON
        assert again.service.stated_preferences == {
            BREAK: "never",
            PreferenceKey("global", "frequency"): "less",
            PreferenceKey("app", "frequency", None, Y): "more",
        }
    finally:
        again.close()


def test_a_file_from_a_newer_moyena_keeps_the_hold_and_only_deleting_works(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "memory"
    stored(folder)
    conn = sqlite3.connect(folder / st.FILENAME)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    before = (folder / st.FILENAME).read_bytes()
    rig = Rig(folder, ALL_ON).start()
    try:
        service = rig.service
        assert not service.preferences_loaded and not service.stated_preferences
        assert service.state is MemoryState.PAUSED and not service.needs_consent
        assert service.notices() == (sv.NOTICE_NEWER, sv.NOTICE_PREFERENCES_UNKNOWN)
        until_no_thread(rig)
        fill_events(rig)
        assert not rig.ask(CountsQuery()).ok
        assert rig.forget(ForgetDay(DAY)) is False
        granted: list[bool] = []
        service.grant_consent(answers=True, activity=True, apps=True, on_done=granted.append)
        rig.poster.until(lambda: bool(granted))
        assert granted == [False]
        service.tick(float(NOON), time.monotonic() + 10_000)  # no retry opens it either
        rig.settle()
        assert (folder / st.FILENAME).read_bytes() == before and not service.preferences_loaded

        assert rig.forget(ForgetEverything()) is True
        assert not folder.exists()
        assert service.state is MemoryState.OFF and service.needs_consent
        assert service.preferences_loaded and service.notices() == (sv.NOTICE_CONSENT,)
        rig.consent()
        assert count(rig.file, "interaction") == 0
    finally:
        rig.close()


def test_a_file_that_cannot_be_read_keeps_the_hold_and_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "memory"
    with running(folder) as first:
        first.service.submit(preference(NOON, "never"))
        first.settle()
    monkeypatch.setattr(st, "BUSY_TIMEOUT_MS", 50)
    holder = sqlite3.connect(folder / st.FILENAME)
    holder.execute("BEGIN EXCLUSIVE")
    mono = Mono()
    rig = Rig(folder, ALL_ON, monotonic=mono)
    try:
        try:
            rig.start()
            service = rig.service
            assert not service.preferences_loaded and service.state is MemoryState.PAUSED
            assert service.notices() == (sv.NOTICE_UNAVAILABLE, sv.NOTICE_PREFERENCES_UNKNOWN)
            service.tick(float(NOON), mono())  # too early
            rig.settle()
            assert not service.preferences_loaded
            mono.skew += sv.RETRY_FIRST_S + 1
            service.tick(float(NOON), mono())  # still busy: the next try comes later
            rig.settle()
            assert not service.preferences_loaded and service.state is MemoryState.PAUSED
        finally:
            holder.rollback()
            holder.close()
        mono.skew += 2 * sv.RETRY_FIRST_S + 1
        service.tick(float(NOON), mono())
        rig.settle()
        assert service.preferences_loaded and service.state is MemoryState.ON
        assert service.stated_preferences == {BREAK: "never"} and service.notices() == ()
    finally:
        rig.close()


def test_a_fault_of_the_memory_thread_costs_no_preference(tmp_path: Path) -> None:
    hook = Hook()
    with running(tmp_path / "memory", step=hook) as rig:
        service = rig.service
        service.submit(preference(NOON, "never"))
        rig.settle()
        hook.kill_at = "group_before_commit"
        service.submit(preference(NOON + 5, "less", topic=None))
        rig.settle()
        until_no_thread(rig)
        assert service.state is MemoryState.PAUSED
        assert sv.NOTICE_CRASHED in service.notices()
        both = {BREAK: "never", PreferenceKey("global", "frequency"): "less"}
        assert service.stated_preferences == both and service.preferences_loaded
        assert count(rig.file, "preference") == 1
        service.submit(answer(NOON))  # nothing more is recorded in this run
        service.submit(preference(NOON + 9, "more", topic="chat"))  # but what is said holds
        both[PreferenceKey("topic", "frequency", "chat")] = "more"
        assert service.stated_preferences == both

        service.tick(float(NOON), time.monotonic() + sv.RETRY_MAX_S + 1)
        rig.settle()
        until_no_thread(rig)
        assert count(rig.file, "preference") == 3 and count(rig.file, "interaction") == 0
        assert sv.NOTICE_PREFERENCES_UNSAVED not in service.notices()

        service.set_settings(OFF)
        rig.consent()  # turned off and on again: one more try
        rig.settle()
        assert service.state is MemoryState.ON and service.stated_preferences == both
        assert service.notices() == ()


def test_a_writer_that_does_not_answer_is_given_up_and_says_so(tmp_path: Path) -> None:
    hook, mono = Hook(), Mono()
    with running(tmp_path / "memory", step=hook, monotonic=mono) as rig:
        service = rig.service
        service.submit(preference(NOON, "never"))
        rig.settle()
        hook.hold("group_before_commit")
        service.submit(answer(NOON))
        assert hook.held.wait(10)
        service.tick(float(NOON), mono())
        assert service.state is MemoryState.ON
        mono.skew += sv.STALL_S + 1
        got: list[QueryResult] = []
        service.query(CountsQuery(), got.append, deadline_s=5.0)
        service.tick(float(NOON), mono())
        assert service.state is MemoryState.PAUSED
        assert sv.NOTICE_STALLED in service.notices()
        assert service.stated_preferences == {BREAK: "never"}
        rig.poster.pump()
        assert got == [QueryResult(service.generation, ok=False)]
        hook.release()
        until_no_thread(rig)


# -- 3: the gate, and what never becomes a row --------------------------------------------


def test_a_value_outside_the_closed_vocabulary_is_refused_at_the_gate(tmp_path: Path) -> None:
    with running(tmp_path / "memory") as rig:
        refused = [
            answer(NOON, kind="a sentence somebody typed"),
            answer(NOON, topic="secret_topic"),
            answer(NOON, reply="I would rather not, thanks"),
            answer(NOON, mode="loud"),
            answer(NOON, started_by="nobody"),
            answer(NOON, moment="some moment"),
            answer(NOON, line_id="A line of words."),
            answer(NOON, thread_id=-1),
            answer(NOON, bundle_id=Y),  # an app without its category
            answer(NOON, bundle_id=Y, app_category="Not A Category"),
            preference(NOON, "sometimes"),
            preference(NOON, "never", topic="not_a_topic"),
            preference(NOON, "never", source="telepathy"),
            preference(NOON, "never", topic=None, bundle_id="https://example.com/a?b"),
            setting(NOON, "Two words"),
            setting(NOON, "quiet", topic="not_a_topic"),
            setting(NOON, "quiet", bundle_id="A Name With Spaces"),
            replace(setting(NOON), setting="Interaction Mode"),
            stint(Y, NOON, category="not_a_category"),
            stint("~/Documents/letter.txt", NOON),
            stint("", NOON),
            stint(Y, NOON, active=-5),
            sitting(1, NOON, end_reason="because"),
            sitting(1, NOON, start_kind="somehow"),
            replace(sitting(1, NOON), key=-1),
            replace(answer(NOON), span=replace(at(NOON), day="2026-01-01")),
            "not an event at all",
        ]
        for event in refused:
            rig.service.submit(event)  # type: ignore[arg-type]
        rig.flush()
        counts = rig.service._gate.rejections
        assert sum(counts.values()) == len(refused) == rig.service.stats()["refused"]
        assert counts[gt.NOT_IN_VOCABULARY] >= 15 and counts[gt.BAD_SHAPE] >= 8
        assert all(count(rig.file, name) == 0 for name in TABLES if name != "meta")
        assert not rig.service.stated_preferences
        assert rig.service.stats()["commits"] <= 2  # the file and the agreement: no more


def test_an_ignored_or_dismissed_bubble_never_becomes_a_row(tmp_path: Path) -> None:
    with running(tmp_path / "memory") as rig:
        for n, reply in enumerate(("ignored", "dismissed", "dismiss", "ignore", "closed", "none")):
            rig.service.submit(answer(NOON + n, reply=reply, thread_id=n))
        rig.service.submit(answer(NOON + 60, reply="take_break"))
        rig.service.tick(float(NOON), 1.0)
        rig.flush()
        assert rows(rig.file, "SELECT reply FROM interaction") == [("take_break",)]
        assert rig.ask(DaySummaryQuery(DAY)).rows[0]["answered"] == 1
        assert rows(rig.file, "SELECT SUM(answered) FROM day_summary") in ([(0,)], [(1,)])
        assert rig.service._gate.rejections[gt.NOT_IN_VOCABULARY] == 6
        # No stored figure counts what was refused.
        assert b"ignored" not in profile_bytes(rig.folder)
        assert b"dismiss" not in profile_bytes(rig.folder)


def test_a_category_that_is_off_records_nothing_of_its_own(tmp_path: Path) -> None:
    settings = replace(ALL_ON, apps=False)
    with running(tmp_path / "memory", settings) as rig:
        fill_events(rig)
        rig.service.submit(preference(NOON, "never", topic=None, bundle_id=Y))
        rig.flush()
        assert count(rig.file, "app") == 0 and count(rig.file, "app_stint") == 0
        assert rows(rig.file, "SELECT app_id FROM interaction") == [(None,)]  # kept, unlinked
        assert count(rig.file, "sitting") == 1
        assert Y.encode() not in profile_bytes(rig.folder)
        assert list(rig.service.stated_preferences) == [BREAK]


# -- Every answer has the shape its reader expects ---------------------------------------------


@pytest.fixture
def full(tmp_path: Path) -> Rig:
    folder = tmp_path / "memory"
    stored(folder)
    return Rig(folder, ALL_ON, clock=Clock(LATER)).start()


def test_a_days_summary_reads_as_the_retriever_reads_it(full: Rig) -> None:
    try:
        result = full.ask(DaySummaryQuery(YESTERDAY))
        assert result.ok and result.complete and result.generation == full.service.generation
        (row,) = result.rows
        figures = retrieval.day_figures(row)
        assert figures is not None and figures.day == YESTERDAY
        assert (figures.active_s, figures.sittings, figures.answered) == (2800, 1, 2)
        assert figures.longest_sitting_s == 2800 and figures.observed_s == 3000
        assert set(row) == set(APPROVED["day_summary"])
        assert full.ask(DaySummaryQuery("2026-01-01")).rows == ()
    finally:
        full.close()


def test_app_usage_is_one_row_for_each_day_and_app(full: Rig) -> None:
    try:
        result = full.ask(AppUsageQuery(YESTERDAY))
        assert result.ok and result.complete
        found = [(r["day"], r["bundle_id"], r["category"], r["active_s"], r["stints"])
                 for r in result.rows]  # fmt: skip
        assert found == [
            (DAY, Y, "code", 1140, 2),
            (DAY, X, "code", 910, 2),
            (YESTERDAY, Y, "code", 1140, 2),
            (YESTERDAY, X, "code", 910, 2),
        ]
        assert all(type(r["app_id"]) is int for r in result.rows)
        first = full.ask(AppUsageQuery("2026-01-01", limit=4))
        assert len(first.rows) == 4 and not first.complete  # six in all
        assert full.ask(AppUsageQuery("2026-01-01", limit=6)).complete
    finally:
        full.close()


def test_recent_answers_read_as_evidence_newest_first(full: Rig) -> None:
    try:
        result = full.ask(RecentAnswersQuery(NOON - 3 * DAY_S))
        assert result.ok and result.complete and len(result.rows) == 6
        evidence = [retrieval.answer_of(row) for row in result.rows]
        assert all(found is not None for found in evidence)
        moments = [found.at for found in evidence if found is not None]
        assert moments == sorted(moments, reverse=True)
        assert {row["bundle_id"] for row in result.rows} == {X, Y}
        assert set(result.rows[0]) == {*APPROVED["interaction"], "bundle_id"}
        assert len(full.ask(RecentAnswersQuery(NOON)).rows) == 2
        assert full.ask(RecentAnswersQuery(0, topic="chat")).rows == ()
        some = full.ask(RecentAnswersQuery(0, topic="break", limit=2))
        assert len(some.rows) == 2 and not some.complete
    finally:
        full.close()


def test_the_preferences_and_every_table_read_as_the_memory_window_reads_them(full: Rig) -> None:
    from moyena.ui import memory_window  # noqa: PLC0415 (Qt: only this test needs it)

    try:
        stated = full.ask(PreferencesQuery())
        assert stated.ok and len(stated.rows) == 4
        assert {row["bundle_id"] for row in stated.rows} == {None, X, Y}
        assert {
            (r["subject_kind"], r["topic"], r["bundle_id"], r["attribute"]): r["value"]
            for r in stated.rows
        } == {
            (k.subject_kind, k.topic, k.bundle_id, k.attribute): v
            for k, v in full.service.stated_preferences.items()
        }
        for name in memory_window.TABLES:
            page = full.ask(TablePageQuery(name))
            assert page.ok and page.complete and page.rows, name
            assert set(page.rows[0]) == set(APPROVED[name]), name
            assert set(memory_window.COLUMNS[name]) <= set(page.rows[0]), name
            if name in memory_window.ROW_ID:
                key = memory_window.ROW_ID[name]
                ids = [row[key] for row in page.rows]
                assert all(type(i) is int for i in ids) and len(set(ids)) == len(ids)
        apps = full.ask(TablePageQuery("app")).rows
        assert {row["bundle_id"] for row in apps} == {X, Y} and all("app_id" in r for r in apps)
        paged = full.ask(TablePageQuery("interaction", offset=4, limit=5))
        assert len(paged.rows) == 2 and paged.complete
        assert not full.ask(TablePageQuery("interaction", limit=5)).complete
        assert not full.ask(TablePageQuery("sqlite_master")).ok
        assert not full.ask(TablePageQuery("interaction; DROP TABLE app")).ok
    finally:
        full.close()


def test_the_counts_are_a_row_for_each_table_and_one_for_the_file(full: Rig) -> None:
    try:
        result = full.ask(CountsQuery())
        assert result.ok and result.complete
        per_table = {r["table"]: r["rows"] for r in result.rows if "table" in r}
        assert per_table == {name: count(full.file, name) for name in TABLES}
        (facts,) = [r for r in result.rows if "table" not in r]
        assert set(facts) == {"size_bytes", "oldest_day", "newest_day"}
        assert facts["oldest_day"] == "2026-12-14" and facts["newest_day"] == DAY
        size = facts["size_bytes"]
        assert isinstance(size, int) and 0 < size <= full.file.stat().st_size
    finally:
        full.close()


def test_recall_gives_yesterdays_figures_and_when_the_last_sitting_ended(full: Rig) -> None:
    try:
        result = full.ask(RecallQuery())
        assert result.ok
        assert {row["table"] for row in result.rows} == {"day_summary", "sitting", "preference"}
        port: MemoryPort = full.service
        snapshots: list[recall.RecallSnapshot] = []
        recall.request_recall(port, snapshots.append, deadline_s=5.0, yesterday=YESTERDAY)
        full.poster.until(lambda: bool(snapshots))
        (snapshot,) = snapshots
        assert snapshot.generation == full.service.generation
        assert snapshot.yesterday is not None and snapshot.yesterday.day == YESTERDAY
        assert snapshot.yesterday.active_s == 2800 and snapshot.yesterday.sittings == 1
        assert snapshot.last_sitting_ended_at == NOON + 3000
        assert dict(snapshot.preferences) == dict(full.service.stated_preferences)
    finally:
        full.close()


def test_an_answer_read_before_a_forget_is_not_delivered_as_if_nothing_happened(
    full: Rig,
) -> None:
    try:
        got: list[QueryResult] = []
        posted = full.poster.posted
        full.service.query(TablePageQuery("interaction"), got.append, deadline_s=5.0)
        deadline = time.monotonic() + 10
        while full.poster.posted == posted and time.monotonic() < deadline:
            time.sleep(0.002)  # the rows are read and wait to be delivered
        full.service.set_settings(OFF)  # the generation moves
        full.poster.until(lambda: bool(got))
        assert got == [QueryResult(full.service.generation, ok=False)]
    finally:
        full.close()


def test_a_query_past_its_deadline_is_answered_not_available(full: Rig) -> None:
    try:
        late = full.ask(CountsQuery(), deadline_s=0.0)
        assert late == QueryResult(full.service.generation, ok=False)
        many: list[QueryResult] = []
        for _ in range(sv.WAITING_MAX + 20):
            full.service.query(CountsQuery(), many.append, deadline_s=5.0)
        full.poster.until(lambda: len(many) == sv.WAITING_MAX + 20)
        assert sum(not r.ok for r in many) >= 20  # more than may wait: refused at once
        assert full.service.stats()["queue_high_water"] <= wr.CONTROL_CAP + 8
    finally:
        full.close()


# -- 6: private apps ------------------------------------------------------------------------------


def test_a_private_app_is_never_written_and_no_total_holds_its_time(tmp_path: Path) -> None:
    with running(tmp_path / "memory", private=[X.upper()]) as rig:
        submit = rig.service.submit
        submit(sitting(1, NOON, 600))
        submit(stint(X, NOON, 300, sitting_key=1))
        submit(stint(Y, NOON + 300, 300, sitting_key=1))
        submit(answer(NOON + 60, sitting_key=1, bundle_id=X, app_category="code"))
        submit(preference(NOON + 61, "never", topic=None, bundle_id=X))
        submit(setting(NOON + 62, bundle_id=X))
        rig.flush()
        assert X.encode() not in profile_bytes(rig.folder)
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(Y,)]
        assert rows(rig.file, "SELECT active_s FROM day_app") == [(300,)]
        assert rows(rig.file, "SELECT app_id, sitting_id FROM interaction") == [(None, 1)]
        assert count(rig.file, "preference") == 0 and count(rig.file, "preference_event") == 0
        assert not rig.service.stated_preferences
        assert rig.service._gate.rejections[gt.PRIVATE_APP] == 3
        assert rig.service._gate.app_links_removed == 1


def test_a_web_app_of_a_private_browser_is_private_too(tmp_path: Path) -> None:
    browser = "com.apple.Safari"
    web_app = "com.apple.Safari.WebApp.0A1B2C3D-canary"
    with running(tmp_path / "memory", private=[browser]) as rig:
        rig.service.submit(stint(web_app, NOON, 300))
        rig.service.submit(stint(browser.lower(), NOON + 300, 300))
        rig.service.submit(stint(Y, NOON + 600, 300))
        rig.flush()
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(Y,)]
        data = profile_bytes(rig.folder).lower()
        assert b"safari" not in data and b"0a1b2c3d" not in data


def test_a_web_app_is_stored_as_its_browser_and_listing_it_makes_the_browser_private(
    tmp_path: Path,
) -> None:
    web_app = "com.google.Chrome.app.abcdefcanary"
    with running(tmp_path / "memory") as rig:
        rig.service.submit(stint(web_app, NOON, 300))
        rig.service.submit(stint(Y, NOON + 300, 300))
        rig.flush()
        assert rows(rig.file, "SELECT bundle_id FROM app ORDER BY 1") == [
            ("com.example.editor",),
            ("com.google.chrome",),
        ]
        assert b"abcdefcanary" not in profile_bytes(rig.folder)
        told: list[ForgetScope] = []
        rig.service.add_forget_listener(told.append)
        rig.service.sync_private_apps([web_app])
        rig.settle()
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(Y,)]
        assert ForgetApp("com.google.chrome") in told
        rig.service.submit(stint("com.google.Chrome", NOON + 900, 300))
        rig.flush()
        assert b"chrome" not in profile_bytes(rig.folder).lower()


def test_whatever_the_rest_of_moyena_holds_private_memory_holds_private_too() -> None:
    listed = [" Com.Apple.Safari ", X.upper(), "com.google.Chrome.app.abcdef", ""]
    gate = gt.MemoryGate(ALL_ON, listed)
    candidates = [
        "com.apple.safari",
        "COM.APPLE.SAFARI",
        "com.apple.Safari.WebApp.1234-ABCD",
        X,
        f"  {X}  ",
        "com.google.Chrome.app.abcdef",
        "com.google.Chrome.app.other",
        "com.google.Chrome",
        "org.mozilla.firefox",
        Y,
        "",
    ]
    covered = [c for c in candidates if webapps.covered_by_private(c, listed)]
    assert len(covered) >= 6
    assert all(gate.is_private(candidate) for candidate in covered)
    # A listed web app shares its stored identifier with its browser and its
    # other web apps, so for memory they are private with it.
    assert gate.is_private("com.google.Chrome") and gate.is_private("com.google.Chrome.app.other")
    assert not gate.is_private(Y) and not gate.is_private("org.mozilla.firefox")
    assert not gate.is_private("")
    assert gt.canonical_bundle_id("com.apple.Safari.WebApp.1234-ABCD") == "com.apple.safari"
    assert gt.canonical_bundle_id("Has Spaces") is None and gt.canonical_bundle_id(7) is None


def test_listing_an_app_as_private_sweeps_it_out_to_the_second(tmp_path: Path) -> None:
    """The file after the sweep is the file of a world in which the app was
    never there (A1), in every table and total."""
    today = "2026-12-18"
    clock = Clock(NOON + 2 * DAY_S)
    with (
        running(tmp_path / "both", clock=clock) as both,
        running(tmp_path / "alone", clock=Clock(NOON + 2 * DAY_S)) as alone,
    ):
        for event in events_of(PLAN):
            both.service.submit(event)
        for event in events_of(PLAN, only=Y):
            alone.service.submit(event)
        both.service.submit(preference(NOON, "never", topic=None, bundle_id=X))
        both.service.submit(answer(NOON, sitting_key=4, bundle_id=X, app_category="code"))
        alone.service.submit(answer(NOON, sitting_key=4))
        for rig in (both, alone):
            rig.flush()
            rig.service.tick(clock.now, 1.0)  # closes the days: their summaries are stored
            rig.settle()
        assert count(both.file, "day_summary", "day < ?", (today,)) >= 3
        assert comparable(both.file) != comparable(alone.file)

        told: list[ForgetScope] = []
        both.service.add_forget_listener(told.append)
        both.service.sync_private_apps([X])
        assert told == [ForgetApp(X)]
        assert not both.service.stated_preferences
        both.settle()
        for rig in (both, alone):
            rig.service.tick(clock.now + 1, 2.0)
            rig.settle()
        assert comparable(both.file) == comparable(alone.file)
        assert X.encode() not in profile_bytes(both.folder)
        assert not (both.folder / fg.MARKER_NAME).exists()
        both.service.sync_private_apps([X])  # the same list again: nothing to do
        both.service.submit(stint(X, NOON + 10, 300))
        both.flush()
        assert comparable(both.file) == comparable(alone.file)

        both.service.sync_private_apps([])  # no longer private: recorded from now on
        both.service.submit(stint(X, NOON + 400, 300))
        both.flush()
        assert count(both.file, "app", "bundle_id = ?", (X,)) == 1


def test_the_private_list_is_swept_every_time_the_file_is_opened(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    stored(folder)
    assert X.encode() in profile_bytes(folder)
    before = count(folder / st.FILENAME, "interaction")
    # The list changed while Moyena was not running.
    with running(folder, private=[X]) as rig:
        assert X.encode() not in profile_bytes(folder)
        assert rows(rig.file, "SELECT bundle_id FROM app") == [(Y,)]
        assert count(rig.file, "interaction") == before  # the answers stay, unlinked
        assert list(rig.service.stated_preferences) == [
            BREAK,
            PreferenceKey("global", "frequency"),
            PreferenceKey("app", "frequency", None, Y),
        ]
        assert rows(rig.file, "SELECT active_s FROM sitting ORDER BY 1") == [(1890,)] * 3


def test_with_memory_off_the_file_is_swept_at_launch_and_whenever_the_list_grows(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "memory"
    stored(folder)
    rig = Rig(folder, OFF, private=[X]).start()
    try:
        # A kept file is swept once at launch; the thread it took is gone again.
        assert rig.service.state is MemoryState.PAUSED
        until_no_thread(rig)
        assert X.encode() not in profile_bytes(folder)
        rig.service.hold_open()  # the Memory window
        rig.settle()
        assert rig.ask(TablePageQuery("app")).rows[0]["bundle_id"] == Y
        rig.service.release()
        until_no_thread(rig)

        rig.service.sync_private_apps([X, Y])  # one more, while nothing runs
        rig.settle()
        until_no_thread(rig)
        assert count(rig.file, "app") == 0 and Y.encode() not in profile_bytes(folder)
        assert count(rig.file, "interaction") == 6
    finally:
        rig.close()


# -- The Memory window while memory is off -----------------------------------------------------


def test_the_file_is_readable_while_paused_and_the_thread_goes_when_nobody_looks(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "memory"
    stored(folder)
    rig = Rig(folder, OFF).start()
    try:
        service = rig.service
        assert service.state is MemoryState.PAUSED and not memory_threads()
        assert not service.stated_preferences and service.preferences_loaded
        assert len(rig.ask(TablePageQuery("interaction")).rows) == 6  # one question
        until_no_thread(rig)

        service.hold_open()
        service.hold_open()
        assert len(rig.ask(TablePageQuery("sitting")).rows) == 3
        rig.settle()
        assert len(memory_threads()) == 1
        assert rig.forget(ForgetDay(YESTERDAY))
        assert len(rig.ask(TablePageQuery("sitting")).rows) == 2
        service.release()
        rig.settle()
        assert len(memory_threads()) == 1  # still held once
        service.release()
        until_no_thread(rig)
        assert service.state is MemoryState.PAUSED
        fill_events(rig)
        rig.settle()
        assert count(rig.file, "interaction") == 4 and not memory_threads()  # nothing recorded
    finally:
        rig.close()


# -- The tick: flushing, closing a day, the clock, the size -------------------------------------


def test_fifty_observations_or_five_minutes_bring_a_flush(tmp_path: Path) -> None:
    with running(tmp_path / "memory") as rig:
        service = rig.service
        service.tick(float(NOON), 1000.0)
        for n in range(sv.FLUSH_AFTER_EVENTS - 1):
            service.submit(stint(Y, NOON + n * 100, 90))
        service.tick(float(NOON), 1001.0)
        rig.settle()
        assert count(rig.file, "app_stint") == 0  # they wait in RAM
        service.submit(stint(Y, NOON + 5000, 90))
        service.tick(float(NOON), 1002.0)
        rig.settle()
        assert count(rig.file, "app_stint") == sv.FLUSH_AFTER_EVENTS

        service.submit(stint(Y, NOON + 6000, 90))
        service.tick(float(NOON), 1002.0 + sv.FLUSH_EVERY_S - 1)
        rig.settle()
        assert count(rig.file, "app_stint") == sv.FLUSH_AFTER_EVENTS
        service.tick(float(NOON), 1002.0 + sv.FLUSH_EVERY_S)
        rig.settle()
        assert count(rig.file, "app_stint") == sv.FLUSH_AFTER_EVENTS + 1


def test_an_answer_is_written_at_once_and_grouped_with_its_neighbours(tmp_path: Path) -> None:
    with running(tmp_path / "memory") as rig:
        before = rig.service.stats()["commits"]
        for n in range(30):
            rig.service.submit(answer(NOON + n, thread_id=n))
        rig.settle()
        assert count(rig.file, "interaction") == 30  # no flush was asked for
        assert rig.service.stats()["commits"] - before <= 30


def test_a_closed_day_is_summarised_at_the_next_tick(tmp_path: Path) -> None:
    clock = Clock(NOON)
    with running(tmp_path / "memory", clock=clock) as rig:
        rig.service.submit(sitting(1, NOON - DAY_S, 1800, active=1700))
        rig.service.submit(answer(NOON - DAY_S + 60))
        rig.flush()
        assert count(rig.file, "day_summary", "dirty = 0") == 0
        rig.service.tick(clock.now, 1.0)
        rig.settle()
        assert rows(
            rig.file, "SELECT day, active_s, sittings, answered FROM day_summary WHERE dirty = 0"
        ) == [(YESTERDAY, 1700, 1, 1)]
        clock.now += DAY_S  # the day turns: today closes too
        rig.service.submit(sitting(2, NOON, 600))
        rig.flush()
        rig.service.tick(clock.now, 2.0)
        rig.settle()
        assert count(rig.file, "day_summary", "dirty = 0") == 2


def test_what_is_past_its_limit_is_purged_and_a_lower_limit_purges_at_once(
    tmp_path: Path,
) -> None:
    clock = Clock(NOON)
    old, older = NOON - 100 * DAY_S, NOON - 200 * DAY_S
    with running(tmp_path / "memory", clock=clock) as rig:
        submit = rig.service.submit
        for key, start in enumerate((older, old, NOON - 40 * DAY_S, NOON), start=1):
            submit(sitting(key, start, 600))
            submit(stint(Y, start, 300, sitting_key=key))
            submit(answer(start + 60, thread_id=key))
            submit(setting(start + 90))
        rig.flush()
        rig.service.tick(clock.now, 1.0)
        rig.settle()
        # Activity is kept 90 days, answers 180, history 365.
        assert count(rig.file, "sitting") == 2 and count(rig.file, "app_stint") == 2
        assert count(rig.file, "interaction") == 3 and count(rig.file, "preference_event") == 4
        assert count(rig.file, "day_summary") == 4 and count(rig.file, "day_hour") == 2

        rig.service.set_settings(
            replace(ALL_ON, retain_activity_days=30, retain_answers_days=30, retain_history_days=30)
        )
        rig.settle()
        assert count(rig.file, "sitting") == 1 and count(rig.file, "interaction") == 1
        assert count(rig.file, "preference_event") == 1
        assert count(rig.file, "day_summary") == 4  # summaries have their own limit
        rig.service.set_settings(replace(rig.service.settings, retain_summaries_days=30))
        rig.settle()
        assert count(rig.file, "day_summary") == 1 and count(rig.file, "day_app") == 1


def test_a_clock_a_week_off_stops_the_purge_until_the_user_confirms_it(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    with running(folder, clock=Clock(NOON)) as rig:
        rig.service.submit(sitting(1, NOON - DAY_S, 600))
        rig.service.submit(answer(NOON))
        rig.flush()
    clock = Clock(NOON + 400 * DAY_S)  # a year and more: everything would be purged
    with running(folder, clock=clock) as rig:
        rig.service.tick(clock.now, 1.0)
        rig.settle()
        assert sv.NOTICE_CLOCK in rig.service.notices()
        assert count(rig.file, "sitting") == 1 and count(rig.file, "interaction") == 1
        rig.service.submit(answer(int(clock.now), thread_id=9))  # recording goes on
        rig.settle()
        assert count(rig.file, "interaction") == 2
    with running(folder, clock=clock) as rig:  # the guard holds over a restart
        rig.service.tick(clock.now, 1.0)
        rig.settle()
        assert sv.NOTICE_CLOCK in rig.service.notices() and count(rig.file, "sitting") == 1
        rig.service.confirm_clock()
        rig.settle()
        assert sv.NOTICE_CLOCK not in rig.service.notices()
        assert count(rig.file, "sitting") == 0 and count(rig.file, "interaction") == 1


def test_at_the_hard_size_limit_activity_stops_and_answers_go_on(tmp_path: Path) -> None:
    limits = wr.Limits(soft_bytes=10**12, hard_bytes=4096)
    with running(tmp_path / "memory", limits=limits) as rig:
        assert sv.NOTICE_FULL in rig.service.notices()
        fill_events(rig)
        rig.flush()
        assert count(rig.file, "sitting") == 0 and count(rig.file, "app_stint") == 0
        assert count(rig.file, "interaction") == 1 and count(rig.file, "preference") == 1
        assert count(rig.file, "preference_event") == 2  # the setting, and what was stated
        assert rig.service._gate.rejections[gt.STORE_FULL] == 2
        assert rig.service.state is MemoryState.ON


def test_over_the_soft_size_limit_the_oldest_activity_is_removed_and_it_says_so(
    tmp_path: Path,
) -> None:
    clock = Clock(NOON)
    limits = wr.Limits(soft_bytes=4096, hard_bytes=10**12)
    with running(tmp_path / "memory", clock=clock, limits=limits) as rig:
        for key, start in enumerate((NOON - 2 * DAY_S, NOON - DAY_S, NOON), start=1):
            rig.service.submit(sitting(key, start, 600))
            rig.service.submit(stint(Y, start, 300, sitting_key=key))
            rig.service.submit(answer(start + 60, thread_id=key))
        rig.flush()
        assert sv.NOTICE_TRIMMED not in rig.service.notices()
        rig.service.tick(clock.now, 1.0)
        rig.settle()
        assert sv.NOTICE_TRIMMED in rig.service.notices()
        assert rows(rig.file, "SELECT day FROM sitting") == [(DAY,)]  # today's stays
        assert rows(rig.file, "SELECT day FROM app_stint") == [(DAY,)]
        assert count(rig.file, "interaction") == 3 and count(rig.file, "day_summary") == 3
        assert sv.NOTICE_FULL not in rig.service.notices()


def test_a_damaged_file_is_replaced_and_the_memory_window_is_told(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    stored(folder)
    data = bytearray((folder / st.FILENAME).read_bytes())
    data[4096 : 4096 * 12] = b"\xff" * (4096 * 11)
    (folder / st.FILENAME).write_bytes(bytes(data))
    rig = Rig(folder, ALL_ON).start()
    try:
        # The new file is empty: it does not hold the user's agreement either.
        assert rig.service.notices() == (sv.NOTICE_DAMAGED, sv.NOTICE_CONSENT)
        assert rig.service.needs_consent and rig.service.state is MemoryState.PAUSED
        assert rig.service.preferences_loaded and not rig.service.stated_preferences
        assert sorted(p.name for p in folder.iterdir()) == [st.FILENAME]
        assert X.encode() not in profile_bytes(folder)
        rig.consent()
        assert count(rig.file, "interaction") == 0
    finally:
        rig.close()


# -- The older reply counts ----------------------------------------------------------------------


def test_the_older_reply_counts_are_taken_in_once(tmp_path: Path) -> None:
    with running(tmp_path / "memory") as rig:
        done: list[bool] = []
        rig.service.import_legacy_counts(
            [
                ("break", "accepted", 3),
                ("break", "declined", 2),
                ("not_a_topic", "accepted", 9),
                ("chat", "shrugged", 9),
                ("chat", "snoozed", -1),
                ("chat", "snoozed", True),
            ],
            done.append,
        )
        rig.poster.until(lambda: bool(done))
        assert done == [True]
        assert rows(rig.file, "SELECT topic, outcome, count FROM legacy_reply_count") == [
            ("break", "accepted", 3),
            ("break", "declined", 2),
        ]
        rig.service.import_legacy_counts([("break", "accepted", 50)], done.append)
        rig.poster.until(lambda: len(done) == 2)
        assert done == [True, True]  # already in: the older file may go
        assert rows(rig.file, "SELECT SUM(count) FROM legacy_reply_count") == [(5,)]


def test_the_older_counts_are_not_taken_in_without_memory_of_answers(tmp_path: Path) -> None:
    with running(tmp_path / "memory", replace(ALL_ON, answers=False)) as rig:
        done: list[bool] = []
        rig.service.import_legacy_counts([("break", "accepted", 3)], done.append)
        rig.poster.until(lambda: bool(done))
        assert done == [False] and count(rig.file, "legacy_reply_count") == 0


# -- Closing ----------------------------------------------------------------------------------


def test_closing_writes_what_was_queued_and_calls_nobody_afterwards(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "memory", ALL_ON).start()
    rig.consent()
    called: list[object] = []
    rig.service.submit(sitting(1, NOON, 600))
    rig.service.submit(stint(Y, NOON, 300, sitting_key=1))
    rig.service.submit(answer(NOON))
    rig.service.submit(preference(NOON))
    rig.service.query(CountsQuery(), called.append, deadline_s=5.0)
    rig.service.forget(ForgetDay("2026-01-01"), called.append)
    rig.service.export(tmp_path / "out.json", called.append)
    started = time.monotonic()
    rig.service.close()
    assert time.monotonic() - started < 2.0
    assert not memory_threads()
    rig.poster.pump()
    assert called == []  # never after close returned
    assert count(rig.file, "sitting") == 1 and count(rig.file, "app_stint") == 1
    assert count(rig.file, "interaction") == 1 and count(rig.file, "preference") == 1
    assert not (tmp_path / "out.json").exists()
    assert sorted(p.name for p in rig.folder.iterdir()) == [st.FILENAME]

    rig.service.submit(answer(NOON + 5, thread_id=8))  # a closed service does nothing
    rig.service.forget(ForgetEverything(), called.append)
    rig.service.start()
    rig.service.tick(float(NOON), 1.0)
    rig.service.close()
    rig.poster.pump()
    assert called == [] and rig.file.exists() and not memory_threads()


def test_a_callback_or_listener_that_raises_breaks_nothing(tmp_path: Path) -> None:
    def broken(_: object) -> None:
        raise ValueError("a callback of the app went wrong")

    with running(tmp_path / "memory") as rig:
        told: list[ForgetScope] = []
        rig.service.add_forget_listener(broken)
        rig.service.add_forget_listener(told.append)
        rig.service.add_forget_listener(told.append)  # once is enough
        rig.service.submit(answer(NOON))
        rig.service.query(CountsQuery(), broken, deadline_s=5.0)
        rig.service.forget(ForgetDay(DAY), broken)
        rig.settle()
        assert told == [ForgetDay(DAY)]
        assert rig.forget(ForgetCategory(Category.ANSWERS))
        assert rig.service.state is MemoryState.ON and rig.ask(CountsQuery()).ok


# -- 13: no log line, error or repr names an app or holds a value ----------------------------------

CANARY_VALUE = "valuecanary77"
SECRETS = ("xcanary", CANARY_VALUE, "editor", "hiddencanary")


def through_every_path(tmp_path: Path) -> None:
    """Everything memory does, with an app and a value that must not be
    seen anywhere, and with every kind of failure on the way."""
    hidden = "com.example.hiddencanary"
    hook = Hook()
    hook.error = lambda: sqlite3.OperationalError(f"near {X}: {CANARY_VALUE}")

    def broken(_: object) -> None:
        raise ValueError(f"{X} {CANARY_VALUE}")

    with running(tmp_path / "memory", clock=Clock(LATER), step=hook, private=[hidden]) as rig:
        service = rig.service
        service.add_forget_listener(broken)
        fill(rig)
        for event in (
            stint(hidden, NOON, 300),
            setting(NOON + 3, CANARY_VALUE, bundle_id=X),
            setting(NOON + 4, CANARY_VALUE, bundle_id=hidden),
            stint(X + " " + CANARY_VALUE, NOON),
            answer(NOON, topic=CANARY_VALUE, bundle_id=X, app_category="code"),
        ):
            service.submit(event)
        rig.flush()
        service.tick(float(LATER), 1.0)
        rig.settle()
        for query in (CountsQuery(), AppUsageQuery("2026-01-01"), TablePageQuery("app"),
                      TablePageQuery(X), RecallQuery(), PreferencesQuery()):  # fmt: skip
            rig.ask(query)
        service.query(TablePageQuery("app"), broken, deadline_s=5.0)

        # Writes, flushes and deletes that fail, with an error that names the app.
        for name in ("group_before_commit", "batch_before_commit", "delete_executed"):
            hook.fail[name] = 1
        service.submit(setting(NOON + 9, CANARY_VALUE, bundle_id=X))
        service.submit(preference(NOON + 10, "less", topic=None, bundle_id=X))
        service.submit(stint(X, NOON + 20, 300))
        rig.flush()
        assert rig.forget(ForgetApp(Y)) is False
        rig.flush()
        # A row the file itself refuses, put past the gate.
        writer = service._writer
        assert writer is not None
        bad = stint(X, NOON + 30, 300, category="Bad " + CANARY_VALUE)
        writer.lanes.put_observation(wr.Write(bad, 10_000, service.generation, service._epoch))
        writer.lanes.put_control(
            wr.Write(
                setting(NOON + 40, "Not A Value " + CANARY_VALUE, bundle_id=X),
                10_001,
                service.generation,
                service._epoch,
            )
        )
        writer.lanes.put_control(wr.Flush(), always=True)
        rig.settle()

        done: list[bool] = []
        service.export(tmp_path / "missing" / "folder" / "out.json", done.append)
        rig.poster.until(lambda: len(done) == 1)
        service.export(tmp_path / "out.json", done.append)
        rig.poster.until(lambda: len(done) == 2)
        assert done == [False, True]
        assert service.state is MemoryState.ON  # a place that cannot be written is no fault
        service.sync_private_apps([hidden, X])
        rig.settle()
        assert rig.forget(ForgetApp(Y)) and rig.forget(ForgetDay(DAY))
        assert rig.forget(ForgetCategory(Category.APPS))
        hook.kill_at = "group_before_commit"
        service.submit(setting(NOON + 50, CANARY_VALUE))
        rig.settle()
        until_no_thread(rig)
        assert rig.forget(ForgetEverything())


def test_no_log_record_names_an_app_or_holds_a_value_on_any_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    through_every_path(tmp_path)
    texts = [record.getMessage() for record in caplog.records]
    texts += [str(record.exc_text) + str(record.exc_info) for record in caplog.records]
    texts += [repr(record.args) for record in caplog.records]
    assert len(caplog.records) >= 10  # the paths above do log
    kinds = " ".join(texts)
    assert "a write failed" in kinds and "a flush failed" in kinds and "forget failed" in kinds
    assert "the file refused" in kinds and "the writer stopped" in kinds
    assert "an export could not be written" in kinds and "forgot (private)" in kinds
    assert "a forget listener failed (ValueError)" in kinds and "a callback failed" in kinds
    for text in texts:
        for secret in SECRETS:
            assert secret not in text.lower(), text


def test_no_repr_or_error_text_names_an_app_or_holds_a_value(tmp_path: Path) -> None:
    folder = tmp_path / "memory"
    with running(folder, private=[X]) as rig:
        rig.service.submit(preference(NOON, "never", topic=None, bundle_id=Y))
        rig.settle()
        key = PreferenceKey("app", "frequency", None, X)
        event = stint(X, NOON, 300)
        order = fg.order_for(ForgetApp(X), NOON, OFFSET)
        tombstone = fg.tombstone_for(ForgetApp(X), 5, NOON)
        assert order is not None and tombstone is not None
        rules = fg.Rules([X])
        rules.add(tombstone)
        things: list[object] = [
            rig.service,
            rig.service._gate,
            rig.service._writer,
            ForgetApp(X),
            order,
            tombstone,
            rules,
            rules.apply(event, 9),
            fg.totals_of(event),
            fg.Marker(folder),
            wr.Sweep(frozenset({X})),
            wr.Write(event, 1, 1, 0),
            wr.Forget(order, tombstone, 1),
            wr.Opened(None, True, 1, (st.StoredPreference(key, "never", NOON),), False, False),
            wr.Forgot(1, True, (key,)),
            wr.Loaded((st.StoredPreference(key, "never", NOON),)),
            st.Deleted(preferences=(key,)),
            st.StoredPreference(key, "never", NOON),
            wr.Batch([wr.Write(event, 1, 1, 0)], [(fg.totals_of(event), 1, 1)]),
        ]
        for thing in things:
            assert "xcanary" not in repr(thing) and "xcanary" not in str(thing), type(thing)
        try:
            rig.service._gate._app(X)
        except Exception as refused:
            assert "xcanary" not in str(refused) and "xcanary" not in repr(refused)
            assert str(refused) == gt.PRIVATE_APP
        else:
            raise AssertionError("a private app passed the gate")

    store = st.Store.open(tmp_path / "direct", now=NOON)
    try:
        bad = stint(X, NOON, 300, category="Bad " + CANARY_VALUE)
        with pytest.raises(sqlite3.Error) as caught, store.write(NOON):
            store.put(bad)
        text = f"{caught.value} {caught.value!r} {st.classify(caught.value)}"
        assert "xcanary" not in text and CANARY_VALUE not in text
        assert "xcanary" not in repr(store) and str(tmp_path) not in repr(Killed())
    finally:
        store.close()
