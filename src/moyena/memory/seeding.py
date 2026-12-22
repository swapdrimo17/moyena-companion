"""What the user's earlier answers taught the behaviour policy, read back.

The policy orders simultaneous moments by how often the user took up each
one: accepted plus snoozed answers per moment topic
(``BehaviourPolicy.seed_preferences``). Without memory those counts come
from the opt-in reply counts. With memory on they are in the memory file:
the answers the user clicked, and the reply counts that were brought along
from ``feedback.json``. This module reads them through the port and adds
them up, so that a restart does not lose them.

Only clicked answers count. A bubble that was ignored or dismissed has no
row and no imported count, and nothing here lets their number be worked
out. What an answer means comes from ``retrieval.answer_of`` (and through
it ``vocab.outcome_of``), as for every other reader of answers. A topic
stored under a name two topics share cannot be told apart afterwards, so it
seeds nothing.

A read that failed, was late, was cut short or was overtaken by a forget
gives ``None``, never a smaller count. Nothing here is logged.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from functools import partial

from moyena.memory.contract import (
    MemoryPort,
    MemoryQuery,
    QueryResult,
    RecentAnswersQuery,
    TablePageQuery,
)
from moyena.memory.retrieval import answer_of
from moyena.memory.vocab import storable_topic
from moyena.state.schema import Topic

SEED_DEADLINE_S = 5.0  # memory's time to read; nothing waits for it meanwhile
SEED_ROWS = 999  # the most rows one answer carries; a topic with more is not read in full
LEGACY_TABLE = "legacy_reply_count"
POSITIVE: frozenset[str] = frozenset({"accepted", "snoozed"})
COUNT_MAX = 1_000_000  # no count is worth more; the policy caps far below

OnCounts = Callable[[Mapping[Topic, int] | None], None]


def seedable(topics: Collection[Topic]) -> dict[str, Topic]:
    """The stored name of each topic that has one of its own. A topic that
    shares its stored name with another is left out."""
    return {topic.value: topic for topic in topics if storable_topic(topic) == topic.value}


def positive_counts(
    answers: Iterable[Mapping[str, object]],
    legacy: Iterable[Mapping[str, object]],
    topics: Collection[Topic],
) -> dict[Topic, int]:
    """Accepted plus snoozed, per topic of ``topics``: the ``interaction``
    rows in ``answers`` (each counted once, whichever query returned it) and
    the ``legacy_reply_count`` rows in ``legacy``. A row that is not an
    answer, has no such outcome or is about any other topic adds nothing."""
    names = seedable(topics)
    counts: dict[Topic, int] = {}
    seen: set[int] = set()
    for row in answers:
        answer = answer_of(row)
        if answer is None or answer.outcome not in POSITIVE or answer.interaction_id in seen:
            continue
        seen.add(answer.interaction_id)
        topic = names.get(answer.topic)
        if topic is not None:
            counts[topic] = min(counts.get(topic, 0) + 1, COUNT_MAX)
    for row in legacy:
        name, count = row.get("topic"), row.get("count")
        topic = names.get(name) if isinstance(name, str) else None
        if topic is None or row.get("outcome") not in POSITIVE:
            continue
        if type(count) is int and count > 0:
            counts[topic] = min(counts.get(topic, 0) + count, COUNT_MAX)
    return counts


def request_positive_counts(
    port: MemoryPort,
    topics: Collection[Topic],
    on_counts: OnCounts,
    *,
    deadline_s: float = SEED_DEADLINE_S,
) -> None:
    """Read the counts for ``topics`` through the port: one query for each
    topic's answers and one for the imported counts, asked together. This
    returns at once. ``on_counts`` is called once, when the port has
    answered them all: with the counts, or with ``None`` when memory is off
    or failing, a read was not made by the deadline (the port then answers
    that it failed), a page was cut short, or anything was forgotten since
    the asking."""
    asked = port.generation
    names = sorted(seedable(topics))
    queries: list[MemoryQuery] = [
        RecentAnswersQuery(since_at=0, topic=name, limit=SEED_ROWS) for name in names
    ]
    queries.append(TablePageQuery(LEGACY_TABLE, offset=0, limit=SEED_ROWS))
    results: list[QueryResult | None] = [None] * len(queries)
    left = set(range(len(queries)))
    asking = True
    finished = False

    def read(result: QueryResult | None) -> bool:
        return (
            result is not None
            and result.ok
            and result.complete
            and result.generation == port.generation
            and len(result.rows) <= SEED_ROWS
        )

    def finish() -> None:
        nonlocal finished
        if finished:
            return
        finished = True
        if asked != port.generation or not all(map(read, results)):
            on_counts(None)
            return
        *pages, legacy = (result.rows for result in results if result is not None)
        on_counts(positive_counts((row for page in pages for row in page), legacy, topics))

    def take(slot: int, result: QueryResult | None) -> None:
        if slot not in left:
            return  # the port answered twice
        left.discard(slot)
        results[slot] = result
        if not left and not asking:
            finish()

    for slot, query in enumerate(queries):
        try:
            port.query(query, partial(take, slot), deadline_s=deadline_s)
        except Exception:
            take(slot, None)
    # Answers given at once are passed on here, outside the calls to the
    # port: an error in ``on_counts`` is then not taken for a port that failed.
    asking = False
    if not left:
        finish()
