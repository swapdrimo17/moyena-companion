"""Milestone 2: what earlier answers taught the policy, read back from memory.

The counts that seed the policy's ordering of moments are accepted plus
snoozed answers per moment topic: the answers the user clicked, and the
reply counts brought along from feedback.json. The rule the reader exists
for: a read that failed, was cut short or was overtaken by a forget gives
nothing at all, never a smaller count; and nothing in it can say how many
bubbles went unanswered.
"""

from __future__ import annotations

import logging

import pytest

from moyena.memory.contract import (
    ForgetDay,
    ForgetEverything,
    NullMemory,
    QueryResult,
    RecentAnswersQuery,
    TablePageQuery,
)
from moyena.memory.seeding import (
    LEGACY_TABLE,
    SEED_DEADLINE_S,
    SEED_ROWS,
    positive_counts,
    request_positive_counts,
    seedable,
)
from moyena.state.schema import MOMENT_TOPICS, Topic
from tests.test_memory_retrieval import NOON_UTC, YESTERDAY, FakePort, Row, answered

RETURN = Topic.MOMENT_RETURN
PAUSE = Topic.MOMENT_PAUSE
FIRST = Topic.MOMENT_FIRST

Got = list[dict[Topic, int] | None]


def moment(row_id: int, topic: Topic, reply: str) -> Row:
    """An ``interaction`` row: an answer clicked on a moment's bubble."""
    return answered(row_id, NOON_UTC - row_id * 60, reply, kind="context", topic=topic.value)


def counted(topic: str, outcome: str, count: object) -> Row:
    """A ``legacy_reply_count`` row."""
    return {"topic": topic, "outcome": outcome, "count": count, "imported_at": NOON_UTC}


def a_memory_of_answers() -> FakePort:
    """Three answers that took a return moment up (two accepted, one put
    off), one that declined it, a declined pause, and one count of each
    outcome brought along for the first moment of the day."""
    port = FakePort()
    port.answers = [
        moment(1, RETURN, "sure"),
        moment(2, RETURN, "remind_in_a_bit"),
        moment(3, RETURN, "looking_for"),
        moment(4, RETURN, "not_now"),
        moment(5, PAUSE, "keep_going"),
    ]
    port.tables[LEGACY_TABLE] = [
        counted(FIRST.value, "accepted", 4),
        counted(FIRST.value, "snoozed", 2),
        counted(FIRST.value, "declined", 30),
        counted(RETURN.value, "accepted", 1),
    ]
    return port


def read(port: FakePort) -> Got:
    got: Got = []
    request_positive_counts(port, MOMENT_TOPICS, lambda counts: got.append(_plain(counts)))
    return got


def _plain(counts: object) -> dict[Topic, int] | None:
    return None if counts is None else dict(counts)  # type: ignore[call-overload]


def test_accepted_and_snoozed_answers_and_brought_along_counts_are_added_per_topic() -> None:
    port = a_memory_of_answers()
    assert read(port) == [{RETURN: 3 + 1, FIRST: 4 + 2}]
    # A topic whose answers were all a no is not there at all, not there with zero.


def test_one_query_for_each_moment_topic_and_one_for_the_counts_within_the_deadline() -> None:
    port = a_memory_of_answers()
    read(port)
    answers = [q for q in port.asked if isinstance(q, RecentAnswersQuery)]
    assert sorted(str(q.topic) for q in answers) == sorted(t.value for t in MOMENT_TOPICS)
    assert {(q.since_at, q.limit) for q in answers} == {(0, SEED_ROWS)}
    tables = [q for q in port.asked if isinstance(q, TablePageQuery)]
    assert [(q.table, q.offset, q.limit) for q in tables] == [(LEGACY_TABLE, 0, SEED_ROWS)]
    assert len(port.asked) == len(MOMENT_TOPICS) + 1
    assert set(port.deadlines) == {SEED_DEADLINE_S}


def test_only_the_topics_asked_for_are_counted() -> None:
    port = a_memory_of_answers()
    got: Got = []
    request_positive_counts(port, {RETURN}, lambda counts: got.append(_plain(counts)))
    assert got == [{RETURN: 4}]
    assert [q.topic for q in port.asked if isinstance(q, RecentAnswersQuery)] == [RETURN.value]


def test_a_topic_stored_under_a_shared_name_seeds_nothing() -> None:
    """ "break" is two topics, one of them the camera's: a stored row cannot
    say which, so neither is asked for and neither is counted."""
    assert seedable({Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.CHAT_PLAIN, RETURN}) == {
        RETURN.value: RETURN
    }
    port = FakePort()
    port.answers = [answered(1, NOON_UTC - 60, "take_break")]  # stored as "break"
    port.tables[LEGACY_TABLE] = [counted("break", "accepted", 9), counted("greet", "accepted", 2)]
    got: Got = []
    topics = {Topic.BREAK_SESSION, Topic.BREAK_FATIGUE, Topic.GREET_RESUMED}
    request_positive_counts(port, topics, lambda counts: got.append(_plain(counts)))
    assert got == [{}]
    assert [type(q) for q in port.asked] == [TablePageQuery]


def test_rows_that_are_not_answers_or_counts_add_nothing() -> None:
    answers: list[Row] = [
        moment(1, RETURN, "sure"),
        moment(1, RETURN, "sure"),  # the same row, returned twice
        moment(2, RETURN, "quiet_here"),  # an answer with no outcome
        moment(3, RETURN, "no_such_reply"),
        {**moment(4, RETURN, "sure"), "interaction_id": None},
        {**moment(5, RETURN, "sure"), "topic": "no_such_topic"},
        {"topic": RETURN.value, "outcome": "accepted"},  # not an interaction row
    ]
    legacy: list[Row] = [
        counted(RETURN.value, "accepted", 2),
        counted(RETURN.value, "dismissed", 50),  # never imported; never counted
        counted(RETURN.value, "ignored", 50),
        counted(RETURN.value, "snoozed", -3),
        counted(RETURN.value, "snoozed", True),
        counted(RETURN.value, "snoozed", "7"),
        counted("no_such_topic", "accepted", 5),
        {"topic": None, "outcome": "accepted", "count": 5},
    ]
    assert positive_counts(answers, legacy, MOMENT_TOPICS) == {RETURN: 1 + 2}
    assert positive_counts([], [], MOMENT_TOPICS) == {}


@pytest.mark.parametrize("failing", [RecentAnswersQuery, TablePageQuery])
def test_a_read_that_failed_in_any_part_gives_nothing(failing: type) -> None:
    port = a_memory_of_answers()
    port.failing = {failing}
    assert read(port) == [None]


def test_a_port_that_raises_gives_nothing_once() -> None:
    port = a_memory_of_answers()
    port.raises = True
    assert read(port) == [None]


def test_memory_that_is_off_gives_nothing() -> None:
    got: Got = []
    request_positive_counts(NullMemory(), MOMENT_TOPICS, lambda counts: got.append(_plain(counts)))
    assert got == [None]


def test_a_topic_with_more_answers_than_one_page_gives_nothing_rather_than_a_part() -> None:
    port = a_memory_of_answers()
    port.answers = [moment(n, RETURN, "sure") for n in range(1, SEED_ROWS + 2)]
    assert read(port) == [None]
    port.answers.pop()
    assert read(port) == [{RETURN: SEED_ROWS + 1, FIRST: 6}]


def test_an_answer_marked_incomplete_gives_nothing() -> None:
    class Cut(FakePort):
        def answer(self, query: object) -> QueryResult:
            result = super().answer(query)  # type: ignore[arg-type]
            if isinstance(query, TablePageQuery):
                return QueryResult(result.generation, result.rows, complete=False)
            return result

    port = Cut()
    port.answers = [moment(1, RETURN, "sure")]
    assert read(port) == [None]


def test_what_was_read_before_everything_was_forgotten_gives_nothing() -> None:
    port = a_memory_of_answers()
    port.hold = True
    got = read(port)
    assert got == [] and len(port.held) == len(MOMENT_TOPICS) + 1
    port.forget(ForgetEverything())
    port.release()
    assert got == [None]


def test_an_answer_of_a_generation_that_is_gone_gives_nothing() -> None:
    port = a_memory_of_answers()
    port.generation = 2
    port.read_generation = 1  # read from the file as it was before the forget
    assert read(port) == [None]


def test_the_answer_comes_once_when_the_last_query_is_in() -> None:
    port = a_memory_of_answers()
    port.hold = True
    got = read(port)
    held, port.held = port.held, []
    for query, on_result in held[:-1]:
        on_result(port.answer(query))
    assert got == []
    port.forget(ForgetDay(YESTERDAY))  # a forget that leaves the generation as it is
    query, on_result = held[-1]
    on_result(port.answer(query))
    on_result(port.answer(query))  # answered twice
    # The port says whether a forget overtook a read (``QueryResult.ok``);
    # what it answers in full, with the generation unchanged, is counted.
    assert got == [{RETURN: 4, FIRST: 6}]


def test_a_port_that_answers_twice_is_heard_once() -> None:
    port = a_memory_of_answers()
    port.twice = True
    assert read(port) == [{RETURN: 4, FIRST: 6}]


def test_nothing_read_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    port = a_memory_of_answers()
    read(port)
    port.fail = True
    read(port)
    assert caplog.records == []
