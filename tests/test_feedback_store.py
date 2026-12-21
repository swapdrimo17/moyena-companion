"""Milestone 1: the opt-in store of aggregate interaction feedback.

Off by default and then it touches no file. On, it keeps counts per dialogue
topic and outcome and nothing else, in a JSON file shaped like the future
SQLite table, replaced atomically. It can be inspected (``summary``) and
deleted (``clear``), loads safely from anything, and only its accepted and
snoozed counts may seed preferences.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from moyena.awareness.model import (
    AppCategory,
    AppIdentity,
    InteractionMode,
    Moment,
    MomentCandidate,
)
from moyena.character.interactions import InteractionKind, InteractionOutcome
from moyena.dialogue import feedback_store as fs
from moyena.dialogue.feedback import FeedbackRecord, FeedbackSink, Outcome, OutcomeSink, Reply
from moyena.dialogue.feedback_store import SCHEMA_VERSION, FeedbackRow, FeedbackStore
from moyena.state.policy import BehaviourPolicy, PolicyConfig
from moyena.state.schema import MOMENT_TOPICS, Topic

CANARY = AppIdentity("com.zzcanary.app", "ZZCANARY App", AppCategory.CODE)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / fs.FILENAME


def record(
    topic: Topic, reply: Reply, kind: InteractionKind = InteractionKind.CONTEXT
) -> FeedbackRecord:
    return FeedbackRecord(12.5, 7, kind, topic.value, reply)


def test_it_is_both_sinks_the_policy_takes() -> None:
    store = FeedbackStore(Path("unused"))
    sink: FeedbackSink = store  # structurally (mypy checks this line)
    assert callable(sink.record)
    assert isinstance(store, OutcomeSink)


def test_off_by_default_and_off_touches_no_file(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema_version": 1, "rows": []}))
    before = path.read_bytes()
    store = FeedbackStore(path)
    assert not store.enabled
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    store.record(record(Topic.MOMENT_PAUSE, Reply.SURE))
    assert store.summary() == () and store.positive_counts() == {}
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == [fs.FILENAME]


def test_nothing_is_written_while_off_even_without_a_file(path: Path) -> None:
    store = FeedbackStore(path)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert not path.exists() and not path.parent.exists()


def test_counts_only_in_rows_shaped_like_the_future_table(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record(record(Topic.MOMENT_PAUSE, Reply.SURE))
    store.record(record(Topic.MOMENT_PAUSE, Reply.REMIND_IN_A_BIT))
    store.record(record(Topic.MOMENT_PAUSE, Reply.NOT_NOW))
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.IGNORED)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.IGNORED)
    store.record(record(Topic.BREAK_SESSION, Reply.TAKE_BREAK, InteractionKind.SUGGEST_BREAK))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"schema_version", "rows"} and data["schema_version"] == SCHEMA_VERSION
    for row in data["rows"]:
        assert set(row) == {"schema_version", "topic", "outcome", "count"}
        assert row["schema_version"] == SCHEMA_VERSION
        assert Topic(row["topic"]) and Outcome(row["outcome"])
        assert type(row["count"]) is int and row["count"] > 0
    assert store.summary() == (
        FeedbackRow(Topic.BREAK_SESSION, Outcome.ACCEPTED, 1),
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 1),
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.SNOOZED, 1),
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.DECLINED, 1),  # "Not now": its own outcome
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.IGNORED, 2),
    )


def test_no_names_ids_replies_or_timestamps_reach_the_file(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    rec = FeedbackRecord(
        123456.789, 4242, InteractionKind.CONTEXT, Topic.MOMENT_SETTLED.value, Reply.SURE
    )
    store.record(rec)
    store.record_outcome(Topic.MOMENT_SETTLED, Outcome.DISMISSED)
    text = path.read_text(encoding="utf-8")
    for row in json.loads(text)["rows"]:
        assert set(row) == {"schema_version", "topic", "outcome", "count"}
    for absent in ("zzcanary", "123456", "4242", '"sure"', "context", "request", "reply"):
        assert absent not in text.lower(), absent


def test_conversations_and_greetings_are_not_counted(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record(record(Topic.CHAT_PLAIN, Reply.JUST_SAYING_HI, InteractionKind.CONVERSATION))
    store.record_outcome(Topic.CHAT_SWITCHED, Outcome.DISMISSED)
    store.record_outcome(Topic.GREET_RETURN, Outcome.IGNORED)
    store.record(record(Topic.MOMENT_PAUSE, Reply.QUIET_HERE))  # an explicit setting, not a count
    store.record(record(Topic.MOMENT_PAUSE, Reply.DONT_DISTURB))
    assert store.summary() == ()


def test_the_write_is_atomic_and_leaves_no_temporary_file(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    good = path.read_bytes()

    def broken_replace(src: str, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)  # logged, not raised
    assert path.read_bytes() == good  # the old file, whole
    assert sorted(p.name for p in path.parent.iterdir()) == [fs.FILENAME]
    monkeypatch.undo()
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert FeedbackStore(path, enabled=True).summary() == (
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 3),
    )


def test_summary_and_a_reload_agree(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    for _ in range(3):
        store.record_outcome(Topic.MOMENT_LONG_STRETCH, Outcome.SNOOZED)
    again = FeedbackStore(path, enabled=True)
    assert again.summary() == store.summary()


def test_clear_deletes_the_file_and_the_counts_stay_deleted(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert path.exists()
    store.clear()
    assert not path.exists() and store.summary() == ()
    assert FeedbackStore(path, enabled=True).summary() == ()
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.SNOOZED)
    assert store.summary() == (FeedbackRow(Topic.MOMENT_PAUSE, Outcome.SNOOZED, 1),)
    store.clear()
    store.clear()  # twice is fine


def test_clear_works_while_off(path: Path) -> None:
    FeedbackStore(path, enabled=True).record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    off = FeedbackStore(path)
    off.clear()
    assert not path.exists()


def test_turning_it_off_forgets_the_counts_in_memory(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    store.set_enabled(False)
    assert store.summary() == () and store.positive_counts() == {}
    assert path.exists()  # until clear
    store.set_enabled(True)
    assert store.summary() == (FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 1),)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{",
        b"\xff\xfe\x00garbage",
        b"[]",
        b"null",
        b'"rows"',
        b'{"schema_version": 1}',
        b'{"schema_version": 1, "rows": {}}',
        b'{"schema_version": "1", "rows": []}',
    ],
)
def test_a_corrupt_or_wrongly_typed_file_reads_as_no_counts(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    store = FeedbackStore(path, enabled=True)
    assert store.summary() == ()
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)  # and it recovers
    assert FeedbackStore(path, enabled=True).summary() == (
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 1),
    )


def test_rows_that_do_not_fit_the_schema_are_skipped(path: Path) -> None:
    good = {"schema_version": 1, "topic": "moment_pause", "outcome": "accepted", "count": 2}
    rows = [
        good,
        {**good, "schema_version": 2},
        {**good, "topic": "ZZCANARY App"},
        {**good, "topic": "com.zzcanary.app"},
        {**good, "topic": 3},
        {**good, "outcome": "loved"},
        {**good, "count": "5"},
        {**good, "count": 1.5},
        {**good, "count": True},
        {**good, "count": -1},
        {**good, "count": 0},
        {**good, "count": 10**12},
        {**good, "topic": "chat_plain"},
        "a string",
        None,
        [1, 2],
    ]
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"schema_version": 1, "rows": rows}), encoding="utf-8")
    store = FeedbackStore(path, enabled=True)
    assert store.summary() == (FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 2),)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert "zzcanary" not in path.read_text(encoding="utf-8").lower()


def test_a_huge_file_is_not_read(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_bytes(b" " * (fs.MAX_FILE_BYTES + 1))
    assert FeedbackStore(path, enabled=True).summary() == ()


def test_an_unwritable_place_is_logged_not_raised(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    store = FeedbackStore(blocker / "sub" / fs.FILENAME, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)  # no exception
    assert store.summary() == (FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 1),)


def test_the_default_place_is_the_apps_data_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from moyena import config  # noqa: PLC0415

    monkeypatch.setattr(config, "default_data_dir", lambda: tmp_path / "moyena-data")
    store = FeedbackStore(enabled=True)
    assert store.path == tmp_path / "moyena-data" / fs.FILENAME
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert store.path.exists()


def test_only_accepted_and_snoozed_counts_seed_preferences(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    for outcome, n in ((Outcome.ACCEPTED, 2), (Outcome.SNOOZED, 1), (Outcome.DISMISSED, 9)):
        for _ in range(n):
            store.record_outcome(Topic.MOMENT_RETURN, outcome)
    for _ in range(9):
        store.record_outcome(Topic.MOMENT_SWITCHING, Outcome.IGNORED)
        store.record_outcome(Topic.MOMENT_SWITCHING, Outcome.DISMISSED)
    assert store.positive_counts() == {Topic.MOMENT_RETURN: 3}
    pol = BehaviourPolicy(PolicyConfig(mode=InteractionMode.COMPANION))
    pol.seed_preferences(store.positive_counts())
    assert pol.preference_weight(Topic.MOMENT_RETURN) > 1.0
    # Dismissals on disk never become a lasting hold or a lower weight.
    assert pol.preference_weight(Topic.MOMENT_SWITCHING) == 1.0
    assert pol.topic_held(Topic.MOMENT_SWITCHING, 0.0) == 0


def test_the_policy_feeds_the_store_through_its_sink(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    pol = BehaviourPolicy(
        PolicyConfig(mode=InteractionMode.COMPANION, startup_hold=False), feedback=store
    )
    from tests.test_interaction_gate import human, show  # noqa: PLC0415

    c = MomentCandidate(Moment.SETTLED_IN, 0.0, 0.0, CANARY, 12.0)
    pol.set_context(0.0, (c,), CANARY)
    d = pol.decide(human(0.0))
    rid = show(pol, d, 0.0)
    pol.acknowledge(rid, InteractionOutcome.DISMISSED, 2.0)
    c2 = MomentCandidate(Moment.LONG_STRETCH, 300.0, 300.0, CANARY, 30.0)
    pol.set_context(300.0, (c2,), CANARY)
    d2 = pol.decide(human(300.0))
    rid2 = show(pol, d2, 300.0)
    assert pol.acknowledge(rid2, InteractionOutcome.ANSWERED, 301.0)
    assert pol.feedback(rid2, Reply.SURE, 301.0)
    assert store.summary() == (
        FeedbackRow(Topic.MOMENT_LONG_STRETCH, Outcome.ACCEPTED, 1),
        FeedbackRow(Topic.MOMENT_SETTLED, Outcome.DISMISSED, 1),
    )
    assert "zzcanary" not in path.read_text(encoding="utf-8").lower()
    assert set(MOMENT_TOPICS) >= {r.topic for r in store.summary()}


def test_the_file_is_readable_by_hand(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert os.path.getsize(path) < 1024
    assert '"topic": "moment_pause"' in path.read_text(encoding="utf-8")


# -- Milestone 1 review: corrupt, newer, leftovers, declines, clearing -----------------


def test_a_deeply_nested_file_reads_as_corrupt_and_does_not_raise(path: Path) -> None:
    path.parent.mkdir(parents=True)
    depth = 100_000  # about 200 KB: past the parser's recursion limit
    path.write_bytes(b"[" * depth + b"]" * depth)
    fs_max = fs.MAX_FILE_BYTES
    assert path.stat().st_size <= fs_max  # read, not skipped for its size
    store = FeedbackStore(path, enabled=True)
    assert store.summary() == () and not store.read_only
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)  # and it recovers
    assert FeedbackStore(path, enabled=True).summary() == (
        FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 1),
    )


def test_a_file_from_a_newer_version_is_left_untouched(path: Path) -> None:
    path.parent.mkdir(parents=True)
    newer = b'{"schema_version": 2, "rows": [{"what": "we do not know"}]}'
    path.write_bytes(newer)
    store = FeedbackStore(path, enabled=True)
    assert store.read_only and store.summary() == ()
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    store.record(record(Topic.MOMENT_PAUSE, Reply.GOING_WELL))
    assert path.read_bytes() == newer  # never written over
    assert store.summary() == ()
    # The user may still delete it, and then counting starts afresh.
    assert store.clear() and not path.exists() and not store.read_only
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    assert store.summary() == (FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 1),)


def test_clear_removes_leftover_temporary_files_and_reports_success(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    # A write killed between its temporary file and the replace leaves one.
    leftover = path.parent / f"{fs.TMP_PREFIX}abc123{fs.TMP_SUFFIX}"
    leftover.write_text('{"schema_version": 1, "rows": []}', encoding="utf-8")
    other = path.parent / "unrelated.txt"
    other.write_text("keep me", encoding="utf-8")
    assert store.clear() is True
    assert sorted(p.name for p in path.parent.iterdir()) == ["unrelated.txt"]
    assert store.clear() is True  # nothing left to delete is still success


def test_clear_reports_a_failure_and_still_forgets_in_memory(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_PAUSE, Outcome.ACCEPTED)
    heard: list[str] = []
    store.add_clear_listener(lambda: heard.append("cleared"))

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only volume")

    monkeypatch.setattr(Path, "unlink", refuse)
    assert store.clear() is False  # the interface can say so
    monkeypatch.undo()
    assert store.summary() == () and store.positive_counts() == {}
    assert heard == ["cleared"]  # seeded preferences go either way


def test_clearing_the_store_resets_the_preferences_it_seeded(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    for _ in range(5):
        store.record_outcome(Topic.MOMENT_RETURN, Outcome.ACCEPTED)
    pol = BehaviourPolicy(PolicyConfig(mode=InteractionMode.COMPANION), feedback=store)
    pol.seed_preferences(store.positive_counts())
    assert pol.preference_weight(Topic.MOMENT_RETURN) > 1.0
    assert store.clear()
    assert pol.preference_weight(Topic.MOMENT_RETURN) == 1.0  # no restart needed
    # The method the app may also call directly.
    pol.seed_preferences({Topic.MOMENT_RETURN: 3})
    pol.forget_preferences()
    assert pol.preference_weight(Topic.MOMENT_RETURN) == 1.0


def test_an_explicit_decline_is_not_a_dismissal(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    store.record(record(Topic.MOMENT_SWITCHING, Reply.NOT_NOW))
    store.record(record(Topic.BREAK_SESSION, Reply.SKIP, InteractionKind.SUGGEST_BREAK))
    store.record(record(Topic.MOMENT_LONG_STRETCH, Reply.KEEP_GOING))
    store.record_outcome(Topic.MOMENT_SWITCHING, Outcome.DISMISSED)  # closed unanswered
    assert store.summary() == (
        FeedbackRow(Topic.BREAK_SESSION, Outcome.DECLINED, 1),
        FeedbackRow(Topic.MOMENT_LONG_STRETCH, Outcome.DECLINED, 1),
        FeedbackRow(Topic.MOMENT_SWITCHING, Outcome.DECLINED, 1),
        FeedbackRow(Topic.MOMENT_SWITCHING, Outcome.DISMISSED, 1),
    )
    assert store.positive_counts() == {}  # never a preference
    text = path.read_text(encoding="utf-8")
    assert '"declined"' in text and "not_now" not in text and "skip" not in text


def test_answers_to_a_lines_question_count_as_accepted_and_keep_no_words(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)
    for reply in (Reply.JUST_THINKING, Reply.ON_A_BREAK, Reply.GOING_WELL, Reply.BIT_TIRING):
        store.record(record(Topic.MOMENT_PAUSE, reply))
    assert store.summary() == (FeedbackRow(Topic.MOMENT_PAUSE, Outcome.ACCEPTED, 4),)
    text = path.read_text(encoding="utf-8").lower()
    for absent in ("thinking", "break", "tiring", "going_well", "bit_tiring"):
        assert absent not in text, absent


def test_the_privacy_note_names_every_outcome_the_file_counts() -> None:
    # The README's privacy section moved to docs/privacy.md.
    note = (Path(__file__).resolve().parents[1] / "docs" / "privacy.md").read_text(encoding="utf-8")
    line = next(ln for ln in note.splitlines() if "`feedback.json`" in ln)
    assert [o.value for o in Outcome if o.value not in line] == []
