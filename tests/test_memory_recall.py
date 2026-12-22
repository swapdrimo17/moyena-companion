"""Milestone 2C: recall across restarts.

The recall snapshot is what a new run starts with; the gate is what the
policy asks before Moyena says something of her own; the recall log keeps
the same record from being brought up twice. The rule the gate exists for:
a stated "never" is in force before her first bubble, and not knowing the
preferences is never taken to mean that there are none.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from moyena.memory import recall
from moyena.memory.contract import (
    Category,
    ForgetApp,
    ForgetCategory,
    ForgetDay,
    ForgetEverything,
    ForgetRecord,
    ForgetScope,
    MemoryState,
    NullMemory,
    PreferenceKey,
    RecallQuery,
)
from moyena.memory.recall import (
    COMPANION_GOVERNED,
    MAX_RECALLS_PER_DAY,
    PREFERENCE_GOVERNED,
    RECALL_HOLD_S,
    GateState,
    RamRecallLog,
    RecallGate,
    RecallLog,
    RecallSnapshot,
    request_recall,
    unseen,
)
from moyena.memory.retrieval import DayFigures, FactKind, MemoryContext
from moyena.memory.vocab import storable_topic
from moyena.state.schema import COMPANION_TOPICS, Topic
from tests.test_memory_retrieval import (
    CANARY_BUNDLE,
    FREQUENCY_IN_CANARY,
    FREQUENCY_OF_EVERYTHING,
    FREQUENCY_OF_NUDGES,
    NOON_UTC,
    TODAY,
    YESTERDAY,
    FakePort,
    Row,
    a_full_memory,
    ask,
    one,
    retriever_over,
    summary,
)

LAST_END = NOON_UTC - 14 * 3600


def sitting(row_id: int, ended_at: int) -> Row:
    """A ``sitting`` row."""
    return {
        "sitting_id": row_id,
        "day": YESTERDAY,
        "started_at": ended_at - 3600,
        "ended_at": ended_at,
        "utc_offset_min": -300,
        "active_s": 3000,
        "start_kind": "return",
        "end_reason": "idle",
    }


def preference_row() -> Row:
    return {
        "pref_id": 1,
        "subject_kind": "topic",
        "topic": "companion_chat",
        "app_id": None,
        "attribute": "frequency",
        "value": "never",
        "stated_at": NOON_UTC,
        "utc_offset_min": -300,
        "source": "reply",
    }


def a_memory_to_recall() -> FakePort:
    port = FakePort()
    port.stated_preferences = {FREQUENCY_OF_NUDGES: "never", FREQUENCY_IN_CANARY: "never"}
    port.recall = [
        summary(YESTERDAY, 11400, 5, 4200),
        sitting(3, LAST_END - 7200),
        sitting(4, LAST_END),
        preference_row(),  # passed over: the preferences come from RAM
    ]
    return port


def recalled(port: FakePort | NullMemory, yesterday: str | None = None) -> list[RecallSnapshot]:
    got: list[RecallSnapshot] = []
    request_recall(port, got.append, yesterday=yesterday)
    return got


# -- The snapshot ------------------------------------------------------------------


def test_the_snapshot_is_yesterday_the_last_sitting_and_the_stated_preferences() -> None:
    port = a_memory_to_recall()
    (snapshot,) = recalled(port)
    assert snapshot.generation == 1
    assert snapshot.yesterday == DayFigures(
        day=YESTERDAY,
        active_s=11400,
        observed_s=13200,
        sittings=5,
        longest_sitting_s=4200,
        answered=2,
        first_activity_q=540,
        last_activity_q=1065,
    )
    assert snapshot.last_sitting_ended_at == LAST_END
    assert dict(snapshot.preferences) == {
        FREQUENCY_OF_NUDGES: "never",
        FREQUENCY_IN_CANARY: "never",
    }
    assert port.asked == [RecallQuery()]
    assert port.deadlines == [RECALL_HOLD_S] == [2.0]


def test_the_snapshot_is_frozen_and_a_copy() -> None:
    port = a_memory_to_recall()
    (snapshot,) = recalled(port)
    port.stated_preferences[FREQUENCY_OF_EVERYTHING] = "less"  # stated after the snapshot
    assert FREQUENCY_OF_EVERYTHING not in snapshot.preferences
    with pytest.raises(AttributeError):
        snapshot.generation = 9  # type: ignore[misc]
    with pytest.raises(TypeError):
        snapshot.preferences[FREQUENCY_OF_EVERYTHING] = "more"  # type: ignore[index]


def test_rows_may_say_which_table_they_are_from() -> None:
    port = a_memory_to_recall()
    port.recall = [
        {"table": "sitting", **sitting(4, LAST_END)},
        {"table": "day_summary", **summary(YESTERDAY, 600, 1, 600)},
        {"table": "preference", **preference_row()},
        {"table": "interaction", "ended_at": NOON_UTC, "active_s": 1, "sittings": 1},  # neither
    ]
    (snapshot,) = recalled(port)
    assert snapshot.yesterday is not None and snapshot.yesterday.active_s == 600
    assert snapshot.last_sitting_ended_at == LAST_END


def test_only_yesterdays_summary_is_yesterday() -> None:
    port = a_memory_to_recall()
    port.recall = [summary("2026-12-12", 9000, 4, 3600), sitting(4, LAST_END)]
    (snapshot,) = recalled(port, yesterday=YESTERDAY)
    assert snapshot.yesterday is None  # the last summarised day was days ago
    assert snapshot.last_sitting_ended_at == LAST_END
    port.recall.append(summary(YESTERDAY, 11400, 5, 4200))
    (snapshot,) = recalled(port, yesterday=YESTERDAY)
    assert snapshot.yesterday is not None and snapshot.yesterday.day == YESTERDAY


def test_the_stated_preferences_survive_a_recall_that_fails() -> None:
    for broken in ("fail", "raises"):
        port = a_memory_to_recall()
        setattr(port, broken, True)
        (snapshot,) = recalled(port)
        assert snapshot.yesterday is None
        assert snapshot.last_sitting_ended_at is None
        assert snapshot.preferences[FREQUENCY_OF_NUDGES] == "never"


def test_a_recall_that_never_answers_calls_back_when_it_does_and_once() -> None:
    port = a_memory_to_recall()
    port.hold = True
    got = recalled(port)
    assert got == []
    port.release()
    assert len(got) == 1
    port.hold, port.twice = False, True
    assert len(recalled(port)) == 1


def test_an_error_in_the_callback_is_not_taken_for_a_broken_port() -> None:
    calls: list[RecallSnapshot] = []

    def broken(snapshot: RecallSnapshot) -> None:
        calls.append(snapshot)
        raise KeyError("the consumer's own bug")

    with pytest.raises(KeyError):
        request_recall(a_memory_to_recall(), broken)
    assert len(calls) == 1
    assert calls[0].yesterday is not None  # the real snapshot, not the one of a failure


def test_with_memory_off_the_snapshot_is_empty() -> None:
    (snapshot,) = recalled(NullMemory())
    assert snapshot == RecallSnapshot(generation=0)
    assert dict(snapshot.preferences) == {}


def test_a_recall_read_before_a_forget_has_no_figures() -> None:
    port = a_memory_to_recall()
    port.hold = True
    got = recalled(port)
    port.forget(ForgetEverything())
    port.read_generation = 1
    port.release()
    assert got == [RecallSnapshot(generation=2)]

    port = a_memory_to_recall()
    port.generation, port.read_generation = 4, 3
    (snapshot,) = recalled(port)
    assert (snapshot.generation, snapshot.yesterday, snapshot.last_sitting_ended_at) == (
        4,
        None,
        None,
    )


def test_malformed_recall_rows_are_passed_over() -> None:
    port = a_memory_to_recall()
    port.recall = [
        {"day": "yesterday", "active_s": 100, "sittings": 1},
        {"day": YESTERDAY, "active_s": -5, "sittings": 1},
        {"ended_at": "late"},
        {"ended_at": True},
        {"ended_at": -1},
    ]
    assert recalled(port) == [
        RecallSnapshot(generation=1, preferences=dict(port.stated_preferences))
    ]


def test_a_snapshots_repr_does_not_say_which_app_a_preference_is_about() -> None:
    (snapshot,) = recalled(a_memory_to_recall())
    assert CANARY_BUNDLE in {key.bundle_id for key in snapshot.preferences}
    assert "zzcanary" not in repr(snapshot).lower()
    assert "preferences=<2>" in repr(snapshot)


# -- The gate ----------------------------------------------------------------------


def a_port_still_loading() -> FakePort:
    port = FakePort()
    port.preferences_loaded = False
    return port


def test_the_gate_holds_everything_from_launch_until_the_preferences_are_loaded() -> None:
    port = a_port_still_loading()
    gate = RecallGate(port, launched_at=10.0)
    assert gate.state(10.0) is GateState.HOLDING
    assert gate.hold_proactive(10.0)
    assert gate.hold_proactive(11.9)
    assert gate.hold_proactive(11.9, Topic.BREAK_SESSION)
    assert gate.hold_proactive(11.9, Topic.COMPANION_CHAT)

    port.preferences_loaded = True  # the copy in RAM is there
    assert gate.state(10.5) is GateState.OPEN
    assert not gate.hold_proactive(10.5)
    assert not gate.hold_proactive(10.5, Topic.BREAK_SESSION)
    assert not gate.hold_proactive(10.5, Topic.COMPANION_CHAT)


def test_what_no_preference_governs_waits_two_seconds_at_most() -> None:
    port = a_port_still_loading()
    gate = RecallGate(port, launched_at=10.0, governed=COMPANION_GOVERNED)
    assert RECALL_HOLD_S == 2.0
    assert gate.hold_proactive(11.99)
    assert gate.hold_proactive(11.99, Topic.BREAK_SESSION)
    assert not gate.hold_proactive(12.0)
    assert not gate.hold_proactive(12.0, Topic.BREAK_SESSION)
    assert not gate.hold_proactive(12.0, "greet")
    assert gate.state(12.0) is GateState.WAITING


def test_a_preference_governed_topic_is_never_released_without_the_preferences() -> None:
    """Loading failed or is slow: the hold stays. It must never fall back to
    "there are no preferences"."""
    port = a_port_still_loading()
    gate = RecallGate(port, launched_at=10.0)
    # A "never" for everything forbids every topic, so every topic waits.
    assert {storable_topic(topic) for topic in Topic} == PREFERENCE_GOVERNED
    assert {topic.value for topic in COMPANION_TOPICS} == COMPANION_GOVERNED
    for now in (10.0, 12.0, 13.0, 3600.0, 30 * 86400.0):
        for topic in Topic:
            assert gate.hold_proactive(now, topic)
            assert gate.hold_proactive(now, topic.value)
            assert gate.forbids(topic)  # not knowing is not "no preference"
            assert gate.blocks(topic, now)
    assert gate.blocks(Topic.BREAK_SESSION, 3600.0)  # a "never" for everything could cover it

    port.stated_preferences = {FREQUENCY_OF_NUDGES: "never"}
    port.preferences_loaded = True
    assert not gate.hold_proactive(3600.0, Topic.COMPANION_CHAT)
    assert not gate.blocks(Topic.COMPANION_CHAT, 3600.0)
    assert gate.blocks(Topic.COMPANION_NUDGE, 3600.0)  # the stated never, in force at once


def test_the_caller_says_which_topics_a_preference_governs() -> None:
    port = a_port_still_loading()
    gate = RecallGate(port, launched_at=0.0, governed={"break"}, cap_s=5.0)
    assert gate.hold_proactive(4.9, Topic.COMPANION_CHAT)
    assert not gate.hold_proactive(5.0, Topic.COMPANION_CHAT)
    assert gate.hold_proactive(900.0, Topic.BREAK_SESSION)
    assert gate.forbids("break")
    assert not gate.forbids("companion_chat")


def test_with_memory_off_the_gate_never_holds() -> None:
    gate = RecallGate(NullMemory(), launched_at=0.0)
    assert gate.state(0.0) is GateState.OPEN
    assert not gate.hold_proactive(0.0)
    assert not gate.hold_proactive(0.0, Topic.COMPANION_CHAT)
    assert not gate.forbids(Topic.COMPANION_CHAT)
    assert not gate.blocks(Topic.COMPANION_CHAT, 0.0)


def test_the_wait_starts_again_when_loading_starts_again() -> None:
    port = FakePort()
    gate = RecallGate(port, launched_at=0.0)
    assert not gate.hold_proactive(50.0)
    port.preferences_loaded = False  # memory was turned on later in the run
    assert gate.hold_proactive(100.0)
    assert gate.hold_proactive(101.9)
    assert not gate.hold_proactive(102.0)
    assert gate.hold_proactive(102.0, Topic.COMPANION_PLAY)


def test_the_gate_forbids_what_the_user_said_never_to() -> None:
    port = FakePort()
    gate = RecallGate(port, launched_at=0.0)
    assert not gate.forbids(Topic.COMPANION_NUDGE)

    port.stated_preferences = {
        FREQUENCY_OF_NUDGES: "never",
        PreferenceKey("topic", "frequency", topic="companion_play"): "less",
        PreferenceKey("topic", "frequency", topic="break"): "never",
        FREQUENCY_IN_CANARY: "never",  # about an app, not a topic
    }
    assert gate.forbids(Topic.COMPANION_NUDGE)  # read from RAM each time, in force at once
    assert gate.forbids("companion_nudge")
    assert not gate.forbids(Topic.COMPANION_PLAY)  # less is not never
    assert not gate.forbids(Topic.COMPANION_CHAT)
    assert gate.forbids(Topic.BREAK_FATIGUE)  # asked under the name it is stored under
    assert gate.forbids(Topic.BREAK_SESSION)  # the two break topics share one stored name
    assert not gate.forbids(Topic.BREAK_REMINDER)

    port.stated_preferences[FREQUENCY_OF_NUDGES] = "normal"
    assert not gate.forbids(Topic.COMPANION_NUDGE)

    port.stated_preferences = {FREQUENCY_OF_EVERYTHING: "never"}
    assert all(gate.forbids(topic) for topic in Topic)
    port.stated_preferences = {FREQUENCY_OF_EVERYTHING: "less"}
    assert not any(gate.forbids(topic) for topic in Topic)


def test_the_gate_keeps_the_snapshot_and_drops_it_when_the_generation_changes() -> None:
    port = a_memory_to_recall()
    gate = RecallGate(port, launched_at=0.0)
    assert gate.snapshot is None
    (snapshot,) = recalled(port)
    assert gate.accept(snapshot)
    assert gate.snapshot is snapshot

    port.generation += 1  # memory was turned off, or everything was forgotten
    assert gate.snapshot is None
    assert not gate.accept(snapshot)  # late, from the forgotten file
    assert gate.snapshot is None

    (fresh,) = recalled(port)
    assert gate.accept(fresh)
    assert gate.snapshot is fresh


@pytest.mark.parametrize(
    "scope",
    [
        ForgetEverything(),
        ForgetDay(YESTERDAY),
        ForgetCategory(Category.ACTIVITY),
        ForgetApp(CANARY_BUNDLE),
    ],
)
def test_the_gate_drops_the_snapshot_when_anything_is_forgotten(scope: ForgetScope) -> None:
    port = a_memory_to_recall()
    gate = RecallGate(port, launched_at=0.0)
    assert len(port.listeners) == 1  # registered through the port
    (snapshot,) = recalled(port)
    assert gate.accept(snapshot)
    port.forget(scope)
    assert gate.snapshot is None


def test_forgetting_everything_leaves_the_gate_with_no_old_preference() -> None:
    port = a_memory_to_recall()
    gate = RecallGate(port, launched_at=0.0)
    assert gate.forbids(Topic.COMPANION_NUDGE)
    port.forget(ForgetEverything())  # the port's copy is cleared with the file
    assert not gate.forbids(Topic.COMPANION_NUDGE)
    assert "zzcanary" not in repr(gate).lower()


def test_the_gate_is_what_holds_a_paused_port_too() -> None:
    port = a_port_still_loading()
    port.state = MemoryState.PAUSED
    gate = RecallGate(port, launched_at=0.0)
    assert gate.blocks(Topic.COMPANION_CHEER, 600.0)


# -- The recall log ------------------------------------------------------------------


def test_the_recall_log_knows_what_was_brought_up() -> None:
    log: RecallLog = RamRecallLog()
    assert not log.seen("interaction:7")
    log.note("interaction:7", TODAY)
    assert log.seen("interaction:7")
    assert not log.seen("interaction:8")


def test_a_record_is_not_brought_up_twice() -> None:
    context = one(ask(retriever_over(a_full_memory())))
    log = RamRecallLog()
    records = [f for f in context.facts if f.kind is FactKind.OUTCOME]
    assert [f.fact_id for f in unseen(records, log)] == ["interaction:7"]
    log.note(records[0].fact_id, TODAY)
    assert unseen(records, log) == ()
    assert unseen(MemoryContext().facts, log) == ()
    assert log.recalls_on(TODAY) == 1 < MAX_RECALLS_PER_DAY
    assert log.recalls_on(YESTERDAY) == 0


def test_the_recall_log_is_bounded() -> None:
    log = RamRecallLog(capacity=3)
    for n in range(1, 6):
        log.note(f"interaction:{n}", TODAY)
    assert len(log) == 3
    assert [log.seen(f"interaction:{n}") for n in range(1, 6)] == [False, False, True, True, True]
    log.note("interaction:3", TODAY)  # said again: it becomes the newest, not a fourth
    log.note("interaction:6", TODAY)
    assert len(log) == 3
    assert log.seen("interaction:3") and not log.seen("interaction:4")
    assert repr(log) == "RamRecallLog(3 of 3)"

    default = RamRecallLog()
    for n in range(2000):
        default.note(f"interaction:{n}", TODAY)
    assert len(default) == 256
    with pytest.raises(ValueError):
        RamRecallLog(capacity=0)


def test_the_recall_log_forgets_what_is_forgotten() -> None:
    def a_log() -> RamRecallLog:
        log = RamRecallLog()
        log.note("interaction:7", TODAY)
        log.note("interaction:70", TODAY)
        log.note(f"day_app:{TODAY}:app_active_estimate.app:{CANARY_BUNDLE}", TODAY)
        log.note(f"preference:app:{CANARY_BUNDLE}:frequency", YESTERDAY)
        log.note("preference:app:com.example.other:frequency", YESTERDAY)
        return log

    log = a_log()
    log.forget(ForgetRecord("interaction", 7))
    assert not log.seen("interaction:7") and log.seen("interaction:70")
    assert len(log) == 4

    log = a_log()
    log.forget(ForgetApp(CANARY_BUNDLE.upper()))
    assert len(log) == 3
    assert not log.seen(f"day_app:{TODAY}:app_active_estimate.app:{CANARY_BUNDLE}")
    assert not log.seen(f"preference:app:{CANARY_BUNDLE}:frequency")
    assert log.seen("preference:app:com.example.other:frequency")

    for scope in (ForgetEverything(), ForgetDay(TODAY), ForgetCategory(Category.ANSWERS)):
        log = a_log()
        log.forget(scope)
        assert len(log) == 0
    assert "zzcanary" not in repr(a_log()).lower()


def test_a_forget_through_the_port_reaches_a_registered_log() -> None:
    port = a_full_memory()
    log = RamRecallLog()
    port.add_forget_listener(log.forget)
    log.note("interaction:7", TODAY)
    port.forget(ForgetEverything())
    assert not log.seen("interaction:7")


def test_recall_brings_in_neither_sqlite_nor_qt_nor_the_store() -> None:
    code = (
        "import sys; import moyena.memory.recall; "
        "heavy = ('sqlite3', '_sqlite3', 'PySide6', 'numpy', 'cv2', 'mediapipe'); "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in heavy "
        "or m == 'moyena.memory.store'))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
    assert "sqlite" not in Path(recall.__file__).read_text().lower()
