"""Milestone 2: bringing the older reply counts along.

``legacy_rows`` reads ``feedback.json`` and says what an import would do; it
never changes the file and never raises. Only accepted, declined and snoozed
counts on known topics are imported; a file from a newer version is left
alone. ``finish_import`` removes the file once the import is on disk.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from moyena.character.interactions import InteractionKind
from moyena.dialogue import feedback_store as fs
from moyena.dialogue.feedback import FeedbackRecord, Outcome, Reply
from moyena.dialogue.feedback_store import FeedbackStore
from moyena.memory import legacy, vocab
from moyena.memory.legacy import LegacyPlan, LegacyRow, finish_import, legacy_rows
from moyena.state.schema import Topic


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / fs.FILENAME


def row(topic: str, outcome: str, count: object, version: object = 1) -> dict[str, object]:
    return {"schema_version": version, "topic": topic, "outcome": outcome, "count": count}


def write(path: Path, rows: list[object], version: object = 1) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": version, "rows": rows}), encoding="utf-8")
    return path.read_bytes()


def as_dict(plan: LegacyPlan) -> dict[tuple[str, str], int]:
    return {(r.topic, r.outcome): r.count for r in plan.rows}


def test_it_reads_the_file_the_reply_counts_wrote(path: Path) -> None:
    assert (legacy.SCHEMA_VERSION, legacy.TMP_PREFIX, legacy.TMP_SUFFIX) == (
        fs.SCHEMA_VERSION,
        fs.TMP_PREFIX,
        fs.TMP_SUFFIX,
    )
    assert (legacy.MAX_COUNT, legacy.MAX_FILE_BYTES) == (fs.MAX_COUNT, fs.MAX_FILE_BYTES)


def test_a_good_file_gives_its_accepted_declined_and_snoozed_counts(path: Path) -> None:
    store = FeedbackStore(path, enabled=True)

    def click(topic: Topic, reply: Reply, times: int) -> None:
        for _ in range(times):
            store.record(FeedbackRecord(1.0, 1, InteractionKind.CONTEXT, topic.value, reply))

    click(Topic.MOMENT_PAUSE, Reply.SURE, 4)
    click(Topic.MOMENT_PAUSE, Reply.REMIND_IN_A_BIT, 2)
    click(Topic.MOMENT_SWITCHING, Reply.NOT_NOW, 3)
    click(Topic.BREAK_SESSION, Reply.TAKE_BREAK, 1)
    for _ in range(5):
        store.record_outcome(Topic.MOMENT_PAUSE, Outcome.IGNORED)
        store.record_outcome(Topic.MOMENT_RETURN, Outcome.DISMISSED)
    before = path.read_bytes()
    plan = legacy_rows(path)
    assert plan.importable and plan.status == legacy.OK
    assert plan.rows == (
        LegacyRow("break_session", "accepted", 1),
        LegacyRow("moment_pause", "accepted", 4),
        LegacyRow("moment_pause", "snoozed", 2),
        LegacyRow("moment_switching", "declined", 3),
    )
    assert (plan.skipped, plan.left_out) == (0, 2)
    assert path.read_bytes() == before  # only read
    assert sorted(p.name for p in path.parent.iterdir()) == [fs.FILENAME]


def test_the_plan_is_what_the_reply_counts_themselves_read(path: Path) -> None:
    """Imported counts keep what the file says: the same rows the store
    showed, without the closed and unanswered ones."""
    rows: list[object] = [
        row(t.value, o.value, n + 1) for n, t in enumerate(Topic) for o in Outcome if n % 3
    ]
    rows += [row("zznotatopic", "accepted", 3), "not a row", row("moment_pause", "accepted", 0)]
    write(path, rows)
    shown = FeedbackStore(path, enabled=True).summary()
    kept = [r for r in shown if r.outcome.value in legacy.IMPORTED_OUTCOMES]
    expected: dict[tuple[str, str], int] = {}
    for r in kept:
        key = (vocab.storable_topic(r.topic), r.outcome.value)
        expected[key] = expected.get(key, 0) + r.count
    plan = legacy_rows(path)
    assert as_dict(plan) == expected and expected
    assert plan.left_out == len(shown) - len(kept)


def test_dismissed_and_ignored_counts_are_never_imported(path: Path) -> None:
    write(
        path,
        [
            row("moment_pause", "dismissed", 40),
            row("moment_pause", "ignored", 60),
            row("moment_pause", "accepted", 2),
        ],
    )
    plan = legacy_rows(path)
    assert plan.rows == (LegacyRow("moment_pause", "accepted", 2),)
    assert plan.left_out == 2  # rows left out, not how many bubbles they counted
    assert {r.outcome for r in plan.rows} <= {"accepted", "declined", "snoozed"}
    assert "40" not in repr(plan) and "60" not in repr(plan)


def test_a_camera_topic_is_imported_as_the_plain_one(path: Path) -> None:
    write(path, [row("break_fatigue", "accepted", 3), row("break_fatigue", "declined", 1)])
    plan = legacy_rows(path)
    plain = vocab.storable_topic(Topic.BREAK_FATIGUE)
    assert plain != "break_fatigue" and plain in vocab.PLAIN_TOPICS
    assert as_dict(plan) == {(plain, "accepted"): 3, (plain, "declined"): 1}
    assert "break_fatigue" not in repr(plan)
    assert all(r.topic in vocab.TOPICS for r in plan.rows)


def test_counts_that_land_on_one_topic_and_outcome_are_added_up(path: Path) -> None:
    rows: list[object] = [
        row("break_fatigue", "accepted", 3),
        row("break_fatigue", "accepted", 4),  # the same row twice
        row("break_session", "accepted", 5),
        row("moment_pause", "snoozed", 1),
        row("moment_pause", "snoozed", 1),
    ]
    write(path, rows)
    expected: dict[tuple[str, str], int] = {}
    for topic, outcome, count in (
        (Topic.BREAK_FATIGUE, "accepted", 7),
        (Topic.BREAK_SESSION, "accepted", 5),
        (Topic.MOMENT_PAUSE, "snoozed", 2),
    ):
        key = (vocab.storable_topic(topic), outcome)
        expected[key] = expected.get(key, 0) + count
    plan = legacy_rows(path)
    assert as_dict(plan) == expected
    assert sum(r.count for r in plan.rows) == 14
    assert len(plan.rows) == len(expected)  # one row for each topic and outcome
    assert plan.skipped == 0


def test_every_topic_that_shares_a_plain_one_is_summed_under_it(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the storable list folds together, the counts follow it."""
    monkeypatch.setattr(legacy, "storable_topic", lambda _topic: "break")
    write(
        path,
        [
            row("break_fatigue", "accepted", 3),
            row("break_session", "accepted", 5),
            row("break_reminder", "accepted", 1),
            row("break_session", "snoozed", 2),
        ],
    )
    plan = legacy_rows(path)
    assert plan.rows == (LegacyRow("break", "accepted", 9), LegacyRow("break", "snoozed", 2))


def test_a_sum_never_passes_the_largest_count(path: Path) -> None:
    most = legacy.MAX_COUNT
    write(path, [row("moment_pause", "accepted", most), row("moment_pause", "accepted", most)])
    assert legacy_rows(path).rows == (LegacyRow("moment_pause", "accepted", most),)


def test_rows_that_do_not_fit_are_skipped_and_counted(path: Path) -> None:
    rows: list[object] = [
        row("moment_pause", "accepted", 2),
        row("zznotatopic", "accepted", 1),  # unknown topic
        row("moment_pause", "zznotanoutcome", 1),  # unknown outcome
        row("moment_pause", "accepted", 0),
        row("moment_pause", "accepted", -4),
        row("moment_pause", "accepted", True),
        row("moment_pause", "accepted", 2.5),
        row("moment_pause", "accepted", "7"),
        row("moment_pause", "accepted", legacy.MAX_COUNT + 1),
        row("moment_pause", "accepted", 1, version=2),
        row("moment_pause", "accepted", 1, version=None),
        row(7, "accepted", 1),  # type: ignore[arg-type]
        "not a row",
        None,
        ["moment_pause", "accepted", 1],
        {},
    ]
    before = write(path, rows)
    plan = legacy_rows(path)
    assert plan.importable
    assert plan.rows == (LegacyRow("moment_pause", "accepted", 2),)
    assert (plan.skipped, plan.left_out) == (len(rows) - 1, 0)
    assert "zznota" not in repr(plan)
    assert path.read_bytes() == before


def test_a_topic_the_reply_counts_never_kept_is_skipped(path: Path) -> None:
    """A conversation is the user's own and a greeting asks nothing: a row
    for one was not written by Moyena."""
    write(
        path,
        [
            row("chat_plain", "accepted", 9),
            row("chat_present", "accepted", 9),
            row("greet_return", "accepted", 9),
            row("greet_resumed", "accepted", 9),
        ],
    )
    plan = legacy_rows(path)
    assert plan.importable and plan.rows == () and plan.skipped == 4
    assert FeedbackStore(path, enabled=True).summary() == ()


def test_a_file_with_no_rows_is_importable_and_imports_nothing(path: Path) -> None:
    write(path, [])
    assert legacy_rows(path) == LegacyPlan(True, legacy.OK)


def test_no_file_is_nothing_to_bring_along(path: Path) -> None:
    assert legacy_rows(path) == LegacyPlan(False, legacy.MISSING)
    assert not path.parent.exists()  # nothing was made
    path.mkdir(parents=True)  # a folder where the file would be
    assert legacy_rows(path) == LegacyPlan(False, legacy.MISSING)


@pytest.mark.parametrize("version", [2, 3, 10**6], ids=str)
def test_a_file_from_a_newer_version_is_left_untouched(path: Path, version: int) -> None:
    before = write(path, [row("moment_pause", "accepted", 5, version)], version)
    plan = legacy_rows(path)
    assert plan == LegacyPlan(False, legacy.NEWER)
    assert plan.rows == ()
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == [fs.FILENAME]
    assert FeedbackStore(path, enabled=True).read_only  # as the old store sees it


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json at all",
        b'{"schema_version": 1, "rows": [',  # cut off in the middle
        b"\xff\xfe\x00 not text",
        b"[1, 2, 3]",
        b'"a string"',
        b"null",
        b"7",
        b'{"rows": []}',  # no version
        b'{"schema_version": "1", "rows": []}',
        b'{"schema_version": 2.0, "rows": []}',
        b'{"schema_version": [2], "rows": []}',
        b'{"schema_version": 0, "rows": []}',
        b'{"schema_version": -3, "rows": []}',
        b'{"schema_version": 1}',
        b'{"schema_version": 1, "rows": {"topic": "moment_pause"}}',
        b'{"schema_version": 1, "rows": "moment_pause"}',
        b"[" * 100_000 + b"]" * 100_000,  # nested too deep to read
        b'{"schema_version": 1, "rows": [], "pad": "' + b"x" * (300 * 1024) + b'"}',  # too big
    ],
    ids=lambda b: b[:24].decode("ascii", "replace") or "empty",
)
def test_a_damaged_file_never_raises_and_imports_nothing(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    plan = legacy_rows(path)
    assert plan == LegacyPlan(False, legacy.DAMAGED)
    assert path.read_bytes() == content  # left as it is
    assert FeedbackStore(path, enabled=True).summary() == ()  # the old store read none either


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"null",
        b'{"schema_version": 1, "rows": "moment_pause"}',
        b'{"schema_version": 1.0, "rows": [%s]}',
        b'{"schema_version": true, "rows": [%s]}',
        b'{"schema_version": 1, "rows": [%s], "more": {"a": [1, 2]}}',
        b'{"schema_version": 2, "rows": [%s]}',
        b'{"schema_version": 0, "rows": [%s]}',
    ],
    ids=lambda b: b[:30].decode("ascii") or "empty",
)
def test_whatever_is_in_the_file_the_plan_is_what_the_old_store_read(
    path: Path, content: bytes
) -> None:
    one = json.dumps(row("moment_pause", "accepted", 6)).encode()
    path.parent.mkdir(parents=True)
    path.write_bytes(content.replace(b"%s", one))
    read = {
        (r.topic.value, r.outcome.value): r.count
        for r in FeedbackStore(path, enabled=True).summary()
    }
    plan = legacy_rows(path)
    assert as_dict(plan) == read
    assert plan.importable == bool(read)


def test_a_file_that_cannot_be_read_never_raises(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(path, [row("moment_pause", "accepted", 2)])

    def refuse(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError("no")

    monkeypatch.setattr(Path, "read_text", refuse)
    assert legacy_rows(path) == LegacyPlan(False, legacy.DAMAGED)


def test_finishing_removes_the_file_and_what_a_killed_write_left(path: Path) -> None:
    write(path, [row("moment_pause", "accepted", 2)])
    leftover = path.parent / f"{fs.TMP_PREFIX}abc123{fs.TMP_SUFFIX}"
    leftover.write_text("{}")
    other = path.parent / "config.toml"
    other.write_text("height = 120\n")
    kept = path.parent / "feedback.json.bak"  # not ours to remove
    kept.write_text("{}")
    assert finish_import(path)
    assert sorted(p.name for p in path.parent.iterdir()) == ["config.toml", "feedback.json.bak"]
    assert finish_import(path)  # again, as the next launch would after a crash
    assert legacy_rows(path) == LegacyPlan(False, legacy.MISSING)


def test_finishing_removes_exactly_what_clearing_the_reply_counts_removes(path: Path) -> None:
    for remove in (finish_import, lambda p: FeedbackStore(p).clear()):
        write(path, [row("moment_pause", "accepted", 2)])
        (path.parent / f"{fs.TMP_PREFIX}one{fs.TMP_SUFFIX}").write_text("{}")
        (path.parent / "notes.tmp").write_text("mine")
        assert remove(path)
        assert sorted(p.name for p in path.parent.iterdir()) == ["notes.tmp"]


def test_finishing_where_there_is_nothing_is_done(tmp_path: Path) -> None:
    assert finish_import(tmp_path / "no such folder" / fs.FILENAME)
    assert list(tmp_path.iterdir()) == []


def test_finishing_says_so_when_the_file_is_still_there(path: Path) -> None:
    path.mkdir(parents=True)  # something that cannot be removed as a file
    (path / "inside").write_text("x")
    assert not finish_import(path)
    assert (path / "inside").exists()


def test_finishing_does_not_tell_the_policy_to_forget_what_it_learned(path: Path) -> None:
    """Clearing the reply counts resets the leanings seeded from them; an
    import keeps the counts, so removing the file this way resets nothing."""
    store = FeedbackStore(path, enabled=True)
    store.record_outcome(Topic.MOMENT_RETURN, Outcome.ACCEPTED)
    cleared: list[bool] = []
    store.add_clear_listener(lambda: cleared.append(True))
    assert legacy_rows(path).rows == (LegacyRow("moment_return", "accepted", 1),)
    assert finish_import(path)
    assert not path.exists() and cleared == []
    assert store.positive_counts() == {Topic.MOMENT_RETURN: 1}


def test_the_outcomes_imported_are_the_three_an_answer_can_have() -> None:
    assert {"accepted", "declined", "snoozed"} == legacy.IMPORTED_OUTCOMES
    assert {o.value for o in Outcome} == legacy.IMPORTED_OUTCOMES | legacy._NOT_EVIDENCE
    assert set(vocab.OUTCOME_OF_REPLY.values()) - {None} == legacy.IMPORTED_OUTCOMES
