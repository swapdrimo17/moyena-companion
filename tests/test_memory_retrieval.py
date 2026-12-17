"""Milestone 2C: retrieval over the memory port.

The retriever keeps the conversation design's shapes and adds how a value is
known and which generation it was read from. It is tested against a small
fake port that answers the named queries from canned rows: stated
preferences always come first and survive every failure, the selection
order and both budgets are fixed, nothing forgotten comes back, no app is
named unless that was asked for, and no line holds a number its fact does
not hold.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import fields
from pathlib import Path

import pytest

from moyena.awareness.model import Knowledge
from moyena.memory import retrieval, vocab
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    AppUsageQuery,
    DaySummaryQuery,
    ForgetDay,
    ForgetEverything,
    ForgetScope,
    MemoryEvent,
    MemoryPort,
    MemoryQuery,
    MemoryState,
    NullMemory,
    OnDone,
    OnResult,
    PreferenceKey,
    QueryResult,
    RecallQuery,
    RecentAnswersQuery,
    TablePageQuery,
)
from moyena.memory.retrieval import (
    CHAR_BUDGET,
    MAX_ITEMS,
    MAX_PENDING,
    MAX_SUPPORTED_ESTIMATES,
    DayFigures,
    DerivedStore,
    Evidence,
    FactKind,
    HabitEvidence,
    MemoryContext,
    MemoryFact,
    MemoryRetriever,
    NullRetriever,
    Purpose,
    RetrievalQuery,
    StructuredRetriever,
    about_app,
    answer_of,
    evidence_for,
    habit_evidence,
    render,
    render_lines,
    select_facts,
)
from moyena.state.schema import DecisionKind

Row = dict[str, object]

NOON_UTC = 1_797_422_400  # 2026-12-16 12:00:00 UTC
OFFSET = -300
TODAY = "2026-12-16"
YESTERDAY = "2026-12-15"
NOW = dt.datetime.fromtimestamp(NOON_UTC, dt.UTC)
HOUR = 3600
DAY = 86400

CANARY_BUNDLE = "com.zzcanary.app"
CANARY_NAME = "ZZCANARY App"

FREQUENCY_OF_EVERYTHING = PreferenceKey("global", "frequency")
FREQUENCY_OF_NUDGES = PreferenceKey("topic", "frequency", topic="companion_nudge")
FREQUENCY_IN_CANARY = PreferenceKey("app", "frequency", bundle_id=CANARY_BUNDLE)


class FakePort:
    """A memory port that answers the named queries from canned rows. It can
    hold its answers back, fail, raise, answer twice, or answer with the
    generation of a file that has been forgotten since."""

    def __init__(self) -> None:
        self.state = MemoryState.ON
        self.generation = 1
        self.preferences_loaded = True
        self.stated_preferences: dict[PreferenceKey, str] = {}
        self.answers: list[Row] = []
        self.summaries: dict[str, Row] = {}
        self.usage: list[Row] = []
        self.tables: dict[str, list[Row]] = {}
        self.recall: list[Row] = []
        self.hold = False
        self.fail = False
        self.raises = False
        self.twice = False
        self.failing: set[type] = set()
        self.read_generation: int | None = None
        self.asked: list[MemoryQuery] = []
        self.deadlines: list[float] = []
        self.held: list[tuple[MemoryQuery, OnResult]] = []
        self.listeners: list[Callable[[ForgetScope], None]] = []

    def submit(self, event: MemoryEvent) -> None:
        return None

    def forget(self, scope: ForgetScope, on_done: OnDone | None = None) -> None:
        for listener in list(self.listeners):
            listener(scope)
        if isinstance(scope, ForgetEverything):
            self.generation += 1
            self.stated_preferences.clear()
        if on_done is not None:
            on_done(True)

    def sync_private_apps(self, bundle_ids: Collection[str]) -> None:
        return None

    def add_forget_listener(self, listener: Callable[[ForgetScope], None]) -> None:
        self.listeners.append(listener)

    def tick(self, wall: float, monotonic: float) -> None:
        return None

    def flush(self) -> None:
        return None

    def export(self, path: Path, on_done: OnDone) -> None:
        on_done(False)

    def close(self, timeout_s: float = 2.0) -> None:
        return None

    def query(self, query: MemoryQuery, on_result: OnResult, *, deadline_s: float = 0.05) -> None:
        self.asked.append(query)
        self.deadlines.append(deadline_s)
        if self.raises:
            raise RuntimeError("the port is broken")
        if self.hold:
            self.held.append((query, on_result))
            return
        on_result(self.answer(query))
        if self.twice:
            on_result(self.answer(query))

    def release(self) -> None:
        """Deliver every answer held back, as the store would, late."""
        held, self.held = self.held, []
        for query, on_result in held:
            on_result(self.answer(query))

    def answer(self, query: MemoryQuery) -> QueryResult:
        if self.fail or type(query) in self.failing:
            return QueryResult(generation=self.generation, ok=False)
        generation = self.generation if self.read_generation is None else self.read_generation
        rows: Sequence[Row] = ()
        complete = True
        if isinstance(query, RecentAnswersQuery):
            found = [
                row
                for row in self.answers
                if _at(row) >= query.since_at
                and (query.topic is None or row.get("topic") == query.topic)
            ]
            found.sort(key=_at, reverse=True)
            rows, complete = found[: query.limit], len(found) <= query.limit
        elif isinstance(query, DaySummaryQuery):
            rows = [self.summaries[query.day]] if query.day in self.summaries else []
        elif isinstance(query, AppUsageQuery):
            rows = [r for r in self.usage if str(r["day"]) >= query.since_day][: query.limit]
        elif isinstance(query, TablePageQuery):
            rows = self.tables.get(query.table, [])[query.offset : query.offset + query.limit]
        elif isinstance(query, RecallQuery):
            rows = self.recall
        return QueryResult(generation=generation, rows=tuple(rows), complete=complete)


def _at(row: Row) -> int:
    at = row.get("at")
    return at if isinstance(at, int) else NOON_UTC


def answered(
    row_id: int,
    at: int,
    reply: str,
    *,
    kind: str = "suggest_break",
    topic: str = "break_session",
    **more: object,
) -> Row:
    """An ``interaction`` row: every column of the table."""
    return {
        "interaction_id": row_id,
        "day": memory_day(at, OFFSET),
        "at": at,
        "utc_offset_min": OFFSET,
        "thread_id": row_id,
        "kind": kind,
        "topic": topic,
        "started_by": "moyena",
        "reply": reply,
        "moment": None,
        "line_id": None,
        "mode": "balanced",
        "sitting_id": 1,
        "sitting_min": 40,
        "app_id": None,
        "policy_version": 1,
        **more,
    }


def summary(day: str, active_s: int, sittings: int, longest_s: int, **more: object) -> Row:
    """A ``day_summary`` row."""
    return {
        "day": day,
        "utc_offset_min": OFFSET,
        "first_activity_q": 9 * 60,
        "last_activity_q": 17 * 60 + 45,
        "active_s": active_s,
        "observed_s": active_s + 1800,
        "sittings": sittings,
        "longest_sitting_s": longest_s,
        "answered": 2,
        "dirty": 0,
        "capped": 0,
        "summary_version": 1,
        "computed_at": NOON_UTC,
        **more,
    }


def used(day: str, bundle_id: str, category: str, active_s: int, stints: int = 3) -> Row:
    """A ``day_app`` row with its app."""
    return {
        "day": day,
        "bundle_id": bundle_id,
        "category": category,
        "active_s": active_s,
        "stints": stints,
    }


def a_full_memory() -> FakePort:
    """Two stated preferences, answers of two kinds over a week, both days'
    summaries and what was in front, with a canary app in every place an
    app could be."""
    port = FakePort()
    port.stated_preferences = {
        FREQUENCY_OF_NUDGES: "never",
        FREQUENCY_OF_EVERYTHING: "less",
        FREQUENCY_IN_CANARY: "never",
    }
    port.answers = [
        answered(7, NOON_UTC - DAY, "remind_later", bundle_id=CANARY_BUNDLE, app_id=5),
        answered(8, NOON_UTC - 2 * HOUR, "take_break"),
        answered(9, NOON_UTC - HOUR, "take_break"),
        answered(
            10, NOON_UTC - 3 * HOUR, "just_browsing", kind="check_in", topic="check_in_active"
        ),
        answered(3, NOON_UTC - 9 * DAY, "skip"),  # too long ago to bring up
    ]
    port.summaries = {
        TODAY: summary(TODAY, 5700, 3, 3000),
        YESTERDAY: summary(YESTERDAY, 11400, 5, 4200),
    }
    port.usage = [
        used(TODAY, CANARY_BUNDLE, "code", 3000),
        used(TODAY, "com.example.mail", "messaging", 600),
        used(YESTERDAY, CANARY_BUNDLE, "code", 2400),
        used(YESTERDAY, "com.example.browser", "browser", 7200),
    ]
    return port


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def retriever_over(
    port: MemoryPort,
    clock: Clock | None = None,
    *,
    app_facts: bool = False,
    **more: object,
) -> StructuredRetriever:
    return StructuredRetriever(
        port,
        now=clock or Clock(),
        utc_offset_min=lambda: OFFSET,
        app_facts=app_facts,
        **more,  # type: ignore[arg-type]
    )


def ask(
    retriever: MemoryRetriever,
    *,
    event: DecisionKind | None = DecisionKind.SUGGEST_BREAK,
    max_items: int = MAX_ITEMS,
    deadline_s: float = 0.05,
) -> list[MemoryContext]:
    got: list[MemoryContext] = []
    query = RetrievalQuery(Purpose.PROACTIVE, event, NOW, max_items)
    retriever.context_for(query, deadline_s=deadline_s, on_context=got.append)
    return got


def one(got: list[MemoryContext]) -> MemoryContext:
    assert len(got) == 1, "the callback runs exactly once"
    return got[0]


def numbers_in(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", text))


def numbers_of(fact: MemoryFact) -> set[str]:
    """Every number the fact holds. The row id in ``fact_id`` and the
    generation are not among them: a line has no business showing either."""
    parts: list[object] = [fact.value, fact.unit, fact.metric, fact.entity, fact.period]
    parts += [fact.sample_count, fact.distinct_days]
    parts += [f"{bound:g}" for bound in fact.interval or ()]
    return numbers_in(" ".join(str(part) for part in parts if part is not None))


def estimate(n: int, *, generation: int = 1, entity: str = "evening") -> MemoryFact:
    return MemoryFact(
        fact_id=f"habit_estimate:{n}",
        evidence=Evidence.SUPPORTED,
        kind=FactKind.HABIT,
        metric="session_minutes",
        entity=entity,
        period="last_28_days",
        value=50 + n,
        unit="min",
        interval=(46.0, 58.5),
        sample_count=44,
        distinct_days=17,
        knowledge=Knowledge.INFERRED,
        generation=generation,
    )


# -- The shapes of the conversation design ---------------------------------------


def test_the_types_keep_the_conversation_designs_names_and_add_two_fields() -> None:
    assert [f.name for f in fields(RetrievalQuery)] == ["purpose", "event", "now", "max_items"]
    assert [f.name for f in fields(MemoryFact)] == [
        "fact_id",
        "evidence",
        "kind",
        "metric",
        "entity",
        "period",
        "value",
        "unit",
        "interval",
        "sample_count",
        "distinct_days",
        "knowledge",  # added by the memory architecture
        "generation",  # added by the memory architecture
    ]
    assert [f.name for f in fields(MemoryContext)] == ["facts", "generation"]
    assert {e.name for e in Evidence} == {"RECORDED", "OBSERVED", "SUPPORTED"}
    assert {k.name for k in FactKind} == {
        "OUTCOME",
        "PREFERENCE",
        "OBSERVATION",
        "HABIT",
        "SUMMARY",
    }
    assert {p.name for p in Purpose} == {"CHAT", "PROACTIVE"}
    assert RetrievalQuery(Purpose.CHAT, None, NOW).max_items == MAX_ITEMS == 6
    assert CHAR_BUDGET == 600


def test_the_evidence_level_follows_from_the_knowledge_label() -> None:
    assert evidence_for(Knowledge.STATED) is Evidence.RECORDED
    assert evidence_for(Knowledge.OBSERVED) is Evidence.OBSERVED
    assert evidence_for(Knowledge.ESTIMATED) is Evidence.OBSERVED
    assert evidence_for(Knowledge.INFERRED, supported=True) is Evidence.SUPPORTED
    # Never passed on: an inference below supported, and what is unknown.
    assert evidence_for(Knowledge.INFERRED) is None
    assert evidence_for(Knowledge.UNKNOWN) is None
    assert evidence_for(Knowledge.UNKNOWN, supported=True) is None


@pytest.mark.parametrize(
    ("knowledge", "evidence"),
    [
        (Knowledge.INFERRED, Evidence.OBSERVED),  # an inference dressed as a count
        (Knowledge.UNKNOWN, Evidence.OBSERVED),
        (Knowledge.ESTIMATED, Evidence.RECORDED),  # an estimate dressed as "you told me"
        (Knowledge.OBSERVED, Evidence.SUPPORTED),
    ],
)
def test_a_fact_cannot_claim_more_than_its_label_allows(
    knowledge: Knowledge, evidence: Evidence
) -> None:
    with pytest.raises(ValueError):
        MemoryFact(
            "day_summary:2026-12-16:active_s",
            evidence,
            FactKind.SUMMARY,
            "active_estimate",
            "computer",
            "today",
            95,
            "min",
            knowledge=knowledge,
            generation=1,
        )


def test_the_null_retriever_gives_an_empty_context_at_once() -> None:
    retriever: MemoryRetriever = NullRetriever()
    context = one(ask(retriever))
    assert context == MemoryContext()
    assert context.facts == ()
    assert retriever.is_current(context)
    assert render_lines(context) == ()


def test_with_memory_off_nothing_is_asked_and_the_context_is_empty() -> None:
    context = one(ask(retriever_over(NullMemory())))
    assert context.facts == ()

    for state in (MemoryState.OFF, MemoryState.PAUSED):
        port = a_full_memory()
        port.stated_preferences = {}
        port.state = state
        assert one(ask(retriever_over(port))).facts == ()
        assert port.asked == []


# -- Stated preferences come first, whatever happens ------------------------------


def stated(context: MemoryContext) -> list[tuple[str, object]]:
    return [(f.entity, f.value) for f in context.facts if f.knowledge is Knowledge.STATED]


THE_PREFERENCES = [("everything", "less"), ("companion_nudge", "never")]


def test_stated_preferences_come_first_and_from_ram() -> None:
    context = one(ask(retriever_over(a_full_memory())))
    assert [f.knowledge for f in context.facts[:2]] == [Knowledge.STATED, Knowledge.STATED]
    assert stated(context) == THE_PREFERENCES
    assert all(f.evidence is Evidence.RECORDED for f in context.facts[:2])
    assert [f.fact_id for f in context.facts[:2]] == [
        "preference:global:frequency",
        "preference:topic:companion_nudge:frequency",
    ]


def test_stated_preferences_survive_when_every_query_fails() -> None:
    port = a_full_memory()
    port.fail = True
    context = one(ask(retriever_over(port)))
    assert stated(context) == THE_PREFERENCES
    assert len(context.facts) == 2  # and nothing a query would have brought


def test_stated_preferences_survive_a_port_that_raises() -> None:
    port = a_full_memory()
    port.raises = True
    context = one(ask(retriever_over(port)))
    assert stated(context) == THE_PREFERENCES
    assert len(context.facts) == 2


def test_stated_preferences_survive_a_timeout() -> None:
    port, clock = a_full_memory(), Clock()
    port.hold = True
    retriever = retriever_over(port, clock)
    got = ask(retriever, deadline_s=0.05)
    assert got == []  # still waiting for the port
    assert retriever.pending == 1
    clock.now += 0.04
    retriever.expire()
    assert got == []  # the deadline has not passed
    clock.now += 0.02
    retriever.expire()
    context = one(got)
    assert stated(context) == THE_PREFERENCES
    assert len(context.facts) == 2
    assert retriever.pending == 0

    port.release()  # the answers arrive after all: too late to count
    assert len(got) == 1


def test_answers_that_arrive_after_the_deadline_bring_nothing() -> None:
    port, clock = a_full_memory(), Clock()
    port.hold = True
    got = ask(retriever_over(port, clock), deadline_s=0.05)
    clock.now += 1.0
    port.release()
    context = one(got)
    assert stated(context) == THE_PREFERENCES
    assert len(context.facts) == 2


def test_a_query_that_fails_costs_only_its_own_facts() -> None:
    port = a_full_memory()
    port.failing = {RecentAnswersQuery}
    context = one(ask(retriever_over(port), max_items=20))
    assert stated(context) == THE_PREFERENCES
    kinds = {f.kind for f in context.facts}
    assert FactKind.SUMMARY in kinds
    assert FactKind.OUTCOME not in kinds
    assert FactKind.OBSERVATION not in kinds


def test_the_callback_runs_once_even_when_the_port_answers_twice() -> None:
    port = a_full_memory()
    port.twice = True
    one(ask(retriever_over(port)))


def test_an_error_in_the_callback_is_the_callers_and_not_a_failed_query() -> None:
    port = a_full_memory()
    calls: list[MemoryContext] = []

    def broken(context: MemoryContext) -> None:
        calls.append(context)
        raise KeyError("the consumer's own bug")

    query = RetrievalQuery(Purpose.PROACTIVE, DecisionKind.SUGGEST_BREAK, NOW)
    with pytest.raises(KeyError):
        retriever_over(port).context_for(query, deadline_s=0.05, on_context=broken)
    assert len(calls) == 1  # not called again with "the port failed"
    assert len(calls[0].facts) == MAX_ITEMS  # and it was given the real context


def test_the_port_is_given_the_deadline() -> None:
    port = a_full_memory()
    ask(retriever_over(port), deadline_s=0.25)
    assert len(port.asked) == 4
    assert set(port.deadlines) == {0.25}


def test_requests_waiting_for_the_port_are_bounded() -> None:
    port = a_full_memory()
    port.hold = True
    retriever = retriever_over(port)
    rounds = [ask(retriever, deadline_s=60.0) for _ in range(MAX_PENDING + 3)]
    assert retriever.pending == MAX_PENDING
    # The oldest gave way: answered with the preferences, nothing else.
    assert [len(got) for got in rounds] == [1] * 3 + [0] * MAX_PENDING
    assert stated(rounds[0][0]) == THE_PREFERENCES


# -- The fixed selection order and the two budgets --------------------------------


def shape(context: MemoryContext) -> list[tuple[str, str, str, str, object]]:
    return [(f.kind.value, f.metric, f.entity, f.period, f.value) for f in context.facts]


EVERYTHING_IN_ORDER = [
    # 1. what the user stated
    ("preference", "frequency", "everything", "current", "less"),
    ("preference", "frequency", "companion_nudge", "current", "never"),
    # 2. answers of the same kind from the last 7 days, the newest first
    ("observation", "choice", "take_break", "last_7_days", 2),
    ("outcome", "choice", "suggest_break", "yesterday", "remind_later"),
    # 3. today and yesterday
    ("summary", "active_estimate", "computer", "today", 95),
    ("summary", "active_estimate", "computer", "yesterday", 190),
    ("summary", "longest_session", "computer", "today", 50),
    ("summary", "longest_session", "computer", "yesterday", 70),
    ("summary", "sessions", "computer", "today", 3),
    ("summary", "sessions", "computer", "yesterday", 5),
    ("summary", "category_active_estimate", "code", "today", 50),
    ("summary", "category_active_estimate", "browser", "yesterday", 120),
    # 4. at most three supported estimates
    ("habit", "session_minutes", "evening", "last_28_days", 50),
    ("habit", "session_minutes", "evening", "last_28_days", 51),
    ("habit", "session_minutes", "evening", "last_28_days", 52),
]


def test_the_selection_order_is_fixed() -> None:
    retriever = retriever_over(
        a_full_memory(), estimates=lambda query: [estimate(n) for n in range(5)], char_budget=5000
    )
    context = one(ask(retriever, max_items=40))
    assert shape(context) == EVERYTHING_IN_ORDER
    assert MAX_SUPPORTED_ESTIMATES == 3


def test_at_most_six_facts_by_default_and_the_first_ones() -> None:
    context = one(ask(retriever_over(a_full_memory())))
    assert shape(context) == EVERYTHING_IN_ORDER[:6]
    for limit in (1, 3):
        cut = one(ask(retriever_over(a_full_memory()), max_items=limit))
        assert shape(cut) == EVERYTHING_IN_ORDER[:limit]
    assert one(ask(retriever_over(a_full_memory()), max_items=0)).facts == ()


def test_the_rendered_lines_stay_inside_the_character_budget() -> None:
    everything = one(ask(retriever_over(a_full_memory(), char_budget=5000), max_items=40))
    lines = render_lines(everything)
    for budget in (0, 40, 120, 200, CHAR_BUDGET):
        context = one(ask(retriever_over(a_full_memory(), char_budget=budget), max_items=40))
        kept = len(context.facts)
        assert context.facts == everything.facts[:kept]  # a cut, never a reshuffle
        assert len("\n".join(lines[:kept])) <= budget
        if kept < len(lines):
            assert len("\n".join(lines[: kept + 1])) > budget
    assert one(ask(retriever_over(a_full_memory(), char_budget=0), max_items=40)).facts == ()


def test_select_facts_takes_no_estimate_below_supported() -> None:
    observed = MemoryFact(
        "interaction:1",
        Evidence.OBSERVED,
        FactKind.OUTCOME,
        "choice",
        "suggest_break",
        "today",
        "skip",
        "option",
        knowledge=Knowledge.OBSERVED,
        generation=1,
    )
    # Only a supported inference fits the last slot; anything else is left out.
    assert select_facts([], [], [], [observed, estimate(1)]) == (estimate(1),)


def test_only_answers_of_the_same_kind_from_the_last_seven_days() -> None:
    port = a_full_memory()
    breaks = one(ask(retriever_over(port), event=DecisionKind.SUGGEST_BREAK, max_items=40))
    check_ins = one(ask(retriever_over(port), event=DecisionKind.CHECK_IN, max_items=40))
    anything = one(ask(retriever_over(port), event=None, max_items=40))

    def chosen(context: MemoryContext) -> set[object]:
        return {
            f.entity if f.kind is FactKind.OBSERVATION else f.value
            for f in context.facts
            if f.kind in (FactKind.OUTCOME, FactKind.OBSERVATION)
        }

    assert chosen(breaks) == {"take_break", "remind_later"}
    assert chosen(check_ins) == {"just_browsing"}
    assert chosen(anything) == {"take_break", "remind_later", "just_browsing"}  # never 'skip'

    # Six memory days back is still within the week; seven is not.
    port.answers = [
        answered(20, NOON_UTC - 6 * DAY, "skip"),
        answered(21, NOON_UTC - 7 * DAY + HOUR, "remind_later"),
    ]
    week = one(ask(retriever_over(port), max_items=40))
    assert chosen(week) == {"skip"}
    (fact,) = [f for f in week.facts if f.kind is FactKind.OUTCOME]
    assert fact.period == "2026-12-10"
    assert render(fact) == "On Thursday you chose 'skip' (suggest break)."


def test_a_count_is_only_given_when_every_answer_was_read() -> None:
    port = FakePort()
    port.answers = [answered(n, NOON_UTC - n * 60, "take_break") for n in range(1, 81)]
    context = one(ask(retriever_over(port)))
    # The page was full: 50 is not how often it was chosen, so no count is said.
    assert [f.kind for f in context.facts] == [FactKind.OUTCOME]
    assert context.facts[0].fact_id == "interaction:1"  # the newest record

    port.answers = port.answers[:4]
    (count,) = one(ask(retriever_over(port))).facts
    assert (count.kind, count.value, count.sample_count, count.distinct_days) == (
        FactKind.OBSERVATION,
        4,
        4,
        1,
    )


# -- Every fact is bound to its source ----------------------------------------------


def test_every_fact_has_a_stable_id_a_unit_and_its_counts() -> None:
    retriever = retriever_over(a_full_memory(), char_budget=5000)
    first = one(ask(retriever, max_items=40))
    again = one(ask(retriever, max_items=40))
    assert [f.fact_id for f in first.facts] == [f.fact_id for f in again.facts]
    assert [f.fact_id for f in first.facts] == [
        "preference:global:frequency",
        "preference:topic:companion_nudge:frequency",
        "interaction:2026-12-16:choice.suggest_break.take_break",
        "interaction:7",
        "day_summary:2026-12-16:active_s",
        "day_summary:2026-12-15:active_s",
        "day_summary:2026-12-16:longest_sitting_s",
        "day_summary:2026-12-15:longest_sitting_s",
        "day_summary:2026-12-16:sittings",
        "day_summary:2026-12-15:sittings",
        "day_app:2026-12-16:category_active_estimate.code",
        "day_app:2026-12-15:category_active_estimate.browser",
    ]
    assert len({f.fact_id for f in first.facts}) == len(first.facts)
    for fact in first.facts:
        assert fact.unit in {"option", "count", "min"}
        assert fact.generation == 1
        assert evidence_for(fact.knowledge) is fact.evidence
        if fact.knowledge is not Knowledge.STATED:
            assert fact.sample_count is not None and fact.sample_count >= 1
            assert fact.distinct_days is not None and fact.distinct_days >= 1
    labels = {f.metric: f.knowledge for f in first.facts}
    assert labels["choice"] is Knowledge.OBSERVED  # which answer was clicked
    assert labels["active_estimate"] is Knowledge.ESTIMATED  # everything in a day table
    assert labels["sessions"] is Knowledge.ESTIMATED


def test_values_are_computed_by_code_from_the_rows() -> None:
    port = FakePort()
    port.summaries = {TODAY: summary(TODAY, 89, 1, 29)}  # seconds: 1 min and 0 min
    port.usage = [
        used(TODAY, "com.example.a", "code", 1000, 2),
        used(TODAY, "com.example.b", "code", 900, 1),
        used(TODAY, "com.example.c", "browser", 1800, 4),
    ]
    facts = {f.metric: f for f in one(ask(retriever_over(port))).facts}
    assert facts["active_estimate"].value == 1
    assert "longest_session" not in facts  # under half a minute: nothing to say
    assert facts["sessions"].value == 1
    # Two code apps together were in front longer than the browser.
    category = facts["category_active_estimate"]
    assert (category.entity, category.value, category.sample_count) == ("code", 32, 3)


def test_a_number_in_a_line_is_a_number_of_its_fact() -> None:
    retriever = retriever_over(
        a_full_memory(),
        app_facts=True,
        estimates=lambda query: [estimate(n) for n in range(3)],
        char_budget=5000,
    )
    context = one(ask(retriever, max_items=40))
    assert len(context.facts) == 18
    seen: set[str] = set()
    for fact in context.facts:
        line = render(fact)
        assert "\n" not in line and len(line) <= 120
        assert numbers_in(line) <= numbers_of(fact), line
        seen |= numbers_in(line)
    assert {"95", "190", "50", "70", "3", "5", "2", "7", "46", "58.5", "44", "17"} <= seen
    # Neither a row id nor a generation is ever written.
    assert render(context.facts[4]) == "Yesterday you chose 'remind later' (suggest break)."


def test_the_wording_follows_the_knowledge_label() -> None:
    context = one(ask(retriever_over(a_full_memory(), char_budget=5000), max_items=40))
    assert render_lines(context) == (
        "You told me the frequency for anything: 'less'.",
        "You told me the frequency for 'companion nudge': 'never'.",
        "In the last 7 days you chose 'take break' 2 times, on 1 day.",
        "Yesterday you chose 'remind later' (suggest break).",
        "Today so far: about 95 min active.",
        "Yesterday: about 190 min active.",
        "Today so far: longest session about 50 min.",
        "Yesterday: longest session about 70 min.",
        "Today so far: about 3 sessions.",
        "Yesterday: about 5 sessions.",
        "Today so far: about 50 min with code apps in front.",
        "Yesterday: about 120 min with browser apps in front.",
    )
    for fact in context.facts:
        line = render(fact)
        assert line.startswith("You told me") == (fact.knowledge is Knowledge.STATED)
        assert ("about " in line) == (fact.knowledge is Knowledge.ESTIMATED)
    assert render(estimate(2)) == (
        "It looks like session minutes for evening is about 52 min (46 to 58.5), "
        "from 44 records on 17 days (last 28 days)."
    )


def test_no_line_says_what_the_user_feels_or_should_do() -> None:
    port = a_full_memory()
    port.answers += [
        answered(30 + n, NOON_UTC - n * 600, reply, kind="context", topic="moment_pause")
        for n, reply in enumerate(sorted(vocab.REPLIES))
    ]
    retriever = retriever_over(
        port, estimates=lambda query: [estimate(1)], char_budget=50_000, app_facts=True
    )
    context = one(ask(retriever, event=None, max_items=200))
    assert len(context.facts) > len(vocab.REPLIES)
    forbidden = re.compile(
        r"\b(feel\w*|tired|stress\w*|focus\w*|productiv\w*|working|bored|should|must|need|"
        r"usually|often|always|typically|habit\w*|tend|because|never|ignored|dismissed|away)\b"
    )
    for line in render_lines(context):
        said = re.sub(r"'[^']*'", "''", line.lower())  # an option's own name is the user's word
        assert forbidden.search(said) is None, line


# -- Nothing forgotten comes back ----------------------------------------------------


def test_a_context_carries_its_generation_and_goes_stale_with_it() -> None:
    port = a_full_memory()
    retriever = retriever_over(port)
    context = one(ask(retriever))
    assert context.generation == 1
    assert retriever.is_current(context)
    port.forget(ForgetEverything())
    assert not retriever.is_current(context)


def test_results_of_an_older_generation_give_an_empty_context() -> None:
    port = a_full_memory()
    port.generation = 3
    port.read_generation = 2  # read from a file that has been forgotten since
    context = one(ask(retriever_over(port)))
    assert context == MemoryContext(facts=(), generation=3)


def test_forgetting_everything_while_the_port_is_asked_gives_an_empty_context() -> None:
    port = a_full_memory()
    port.hold = True
    retriever = retriever_over(port)
    got = ask(retriever, deadline_s=5.0)
    port.forget(ForgetEverything())
    port.stated_preferences = {FREQUENCY_OF_EVERYTHING: "more"}  # stated after the forget
    port.read_generation = 1  # the rows were read before it
    port.release()
    context = one(got)
    assert context == MemoryContext(facts=(), generation=2)
    assert retriever.is_current(context)

    # The next request is of the new generation and has the new preference.
    port.hold, port.read_generation = False, None
    assert stated(one(ask(retriever))) == [("everything", "more")]


def test_a_forget_of_any_scope_voids_what_was_asked_before_it() -> None:
    port = a_full_memory()
    port.hold = True
    got = ask(retriever_over(port), deadline_s=5.0)
    port.forget(ForgetDay(YESTERDAY))  # the generation stays; the rows in flight may hold the day
    port.release()
    assert one(got).facts == ()


# -- Apps -------------------------------------------------------------------------


def test_no_app_is_in_any_fact_or_line_by_default() -> None:
    port = a_full_memory()
    retriever = retriever_over(port, app_name=lambda bundle: CANARY_NAME, char_budget=5000)
    context = one(ask(retriever, event=None, max_items=40))
    assert len(context.facts) == 13
    assert not any(about_app(fact) for fact in context.facts)
    told = [repr(context), *map(repr, context.facts), *render_lines(context)]
    told += [retriever.render(fact) for fact in context.facts]
    told += [str(fact) for fact in context.facts] + [repr(retriever)]
    for text in told:
        assert "zzcanary" not in text.lower()
        assert "com." not in text.lower()
    # The kind of app is a fact; which app is not.
    assert "code" in {f.entity for f in context.facts}


def test_app_facts_are_a_choice_and_an_app_is_named_only_through_the_callable() -> None:
    names = {CANARY_BUNDLE: CANARY_NAME, "com.example.browser": "  Example\nBrowser  "}
    retriever = retriever_over(
        a_full_memory(), app_facts=True, app_name=lambda bundle: names[bundle], char_budget=5000
    )
    context = one(ask(retriever, max_items=40))
    apps = [fact for fact in context.facts if about_app(fact)]
    assert [(f.metric, f.period, f.value) for f in apps] == [
        ("frequency", "current", "never"),
        ("app_active_estimate", "today", 50),
        ("app_active_estimate", "yesterday", 120),
    ]
    assert [retriever.render(fact) for fact in apps] == [
        "You told me the frequency for ZZCANARY App: 'never'.",
        "Today so far: about 50 min with ZZCANARY App in front.",
        "Yesterday: about 120 min with Example Browser in front.",
    ]
    # Without the callable an app has no name, and its identifier is never one.
    assert [render(fact) for fact in apps] == [
        "You told me the frequency for one app: 'never'.",
        "Today so far: about 50 min with one app in front.",
        "Yesterday: about 120 min with one app in front.",
    ]

    def no_name(bundle_id: str) -> str:
        raise LookupError("the app is gone")

    assert render(apps[1], app_name=no_name) == "Today so far: about 50 min with one app in front."
    # A repr can reach a log: even here it does not say which app.
    for text in [repr(context), *map(repr, apps)]:
        assert "zzcanary" not in text.lower()
        assert "com." not in text


# -- Only what the user answered -------------------------------------------------------


def test_only_clicked_answers_from_the_closed_vocabulary_become_facts() -> None:
    port = FakePort()
    good = answered(1, NOON_UTC - HOUR, "take_break")
    port.answers = [
        good,
        answered(2, NOON_UTC - 60, "dismissed"),  # no such answer exists
        answered(3, NOON_UTC - 61, "ignored"),
        answered(4, NOON_UTC - 62, "no_response"),
        answered(5, NOON_UTC - 63, "Take a break, please"),  # the words of a button
        answered(6, NOON_UTC - 64, "skip", kind="made_up"),
        answered(7, NOON_UTC - 65, "skip", topic="break_fatigue"),  # a camera topic is never stored
        {"topic": "break_session", "outcome": "declined", "count": 12, "imported_at": NOON_UTC},
        {**good, "interaction_id": None},
        {**good, "interaction_id": True},
        {**good, "day": "yesterday"},
        {**good, "at": "noon"},
    ]
    context = one(ask(retriever_over(port)))
    assert [f.fact_id for f in context.facts] == ["interaction:1"]
    assert answer_of(port.answers[1]) is None


def test_habit_evidence_is_clicked_answers_and_estimated_activity_only() -> None:
    port = a_full_memory()
    port.tables = {
        "day_summary": [
            summary(YESTERDAY, 11400, 5, 4200),
            summary("2026-12-14", 9000, 4, 3600),
            summary("2026-12-13", 600, 1, 600, dirty=1),  # not recomputed yet
            summary("2026-11-01", 7200, 3, 3000),  # before the window
        ],
        "legacy_reply_count": [
            {"topic": "break_session", "outcome": "declined", "count": 40, "imported_at": NOON_UTC}
        ],
    }
    got: list[HabitEvidence] = []
    habit_evidence(port, got.append, since_at=NOON_UTC - 28 * DAY, since_day="2026-11-18")
    (evidence,) = got
    assert evidence.complete
    assert evidence.generation == 1
    assert [a.interaction_id for a in evidence.answers] == [3, 7, 10, 8, 9]  # oldest first
    assert [d.day for d in evidence.days] == ["2026-12-14", YESTERDAY]
    assert evidence.days[1].observed_s == 11400 + 1800  # how long memory was recording
    assert evidence.answers[1].sitting_min == 40
    # The imported counts have no dates: the table is not even asked for.
    asked = [q.table for q in port.asked if isinstance(q, TablePageQuery)]
    assert asked == ["day_summary", "day_summary"]
    assert not any(isinstance(q, AppUsageQuery) for q in port.asked)
    assert "zzcanary" not in repr(evidence).lower()


def test_the_denominator_of_a_rate_is_answered_bubbles_only() -> None:
    port = a_full_memory()
    got: list[HabitEvidence] = []
    habit_evidence(port, got.append, since_at=NOON_UTC - 28 * DAY, since_day="2026-11-18")
    evidence = got[0]
    assert evidence.rate_parts("take_break", kind="suggest_break") == (2, 4)
    assert evidence.rate_parts("take_break") == (2, 5)
    assert evidence.rate_parts("just_browsing", topic="check_in_active") == (1, 1)
    # No field anywhere counts bubbles shown, so nothing can be divided by them.
    names = {f.name for f in fields(HabitEvidence)} | {f.name for f in fields(DayFigures)}
    assert not {"shown", "ignored", "dismissed", "unanswered"} & names


def test_habit_evidence_uses_the_outcome_table_when_there_is_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port = a_full_memory()
    got: list[HabitEvidence] = []
    if not hasattr(vocab, "outcome_of"):
        habit_evidence(port, got.append, since_at=NOON_UTC - DAY, since_day=YESTERDAY)
        assert {a.outcome for a in got.pop().answers} == {None}  # the raw replies only

    table = {"take_break": "accepted", "remind_later": "snoozed", "just_browsing": "nonsense"}
    monkeypatch.setattr(vocab, "outcome_of", table.get, raising=False)
    habit_evidence(port, got.append, since_at=NOON_UTC - 2 * DAY, since_day=YESTERDAY)
    evidence = got.pop()
    assert [(a.reply, a.outcome) for a in evidence.answers] == [
        ("remind_later", "snoozed"),
        ("just_browsing", None),  # not an outcome: left out, never passed on
        ("take_break", "accepted"),
        ("take_break", "accepted"),
    ]
    assert evidence.rate_parts("accepted") == (2, 4)


def test_habit_evidence_is_empty_when_memory_fails_or_forgets() -> None:
    got: list[HabitEvidence] = []
    habit_evidence(NullMemory(), got.append, since_at=0, since_day="2026-01-01")
    assert got.pop() == HabitEvidence(generation=0)

    port = a_full_memory()
    port.failing = {TablePageQuery}
    habit_evidence(port, got.append, since_at=0, since_day="2026-01-01")
    assert got.pop() == HabitEvidence(generation=1)  # no half picture

    port = a_full_memory()
    port.raises = True
    habit_evidence(port, got.append, since_at=0, since_day="2026-01-01")
    assert got.pop() == HabitEvidence(generation=1)

    port = a_full_memory()
    port.hold = True
    habit_evidence(port, got.append, since_at=0, since_day="2026-01-01")
    port.forget(ForgetEverything())
    port.read_generation = 1
    port.release()
    assert got == [HabitEvidence(generation=2)]


def test_habit_evidence_says_when_it_could_not_read_everything() -> None:
    port = FakePort()
    port.answers = [answered(n, NOON_UTC - n * 60, "take_break") for n in range(1, 31)]
    got: list[HabitEvidence] = []
    habit_evidence(port, got.append, since_at=0, since_day="2026-01-01", max_answers=10)
    evidence = got.pop()
    assert len(evidence.answers) == 10
    assert not evidence.complete  # a rate from this would be a rate of a part


# -- What is promised about the package ------------------------------------------------


def test_a_derived_store_is_built_from_rows_and_never_the_other_way_round() -> None:
    class Index:
        revision = 0

        def rebuild(self) -> None:
            self.revision += 1

        def forget(self, scope: ForgetScope) -> None:
            self.revision = 0

    store: DerivedStore = Index()  # structurally (mypy checks this line)
    store.rebuild()
    assert store.revision == 1
    rule = " ".join((DerivedStore.__doc__ or "").split())
    assert "built only from SQLite rows, never the other way round" in rule
    assert set(vars(DerivedStore)) >= {"rebuild", "forget", "revision"}


def test_retrieval_brings_in_neither_sqlite_nor_qt_nor_the_store() -> None:
    code = (
        "import sys; import moyena.memory.retrieval; "
        "heavy = ('sqlite3', '_sqlite3', 'PySide6', 'numpy', 'cv2', 'mediapipe'); "
        "print(sorted(m for m in sys.modules if m.split('.')[0] in heavy "
        "or m == 'moyena.memory.store'))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
    source = Path(retrieval.__file__).read_text()
    assert "sqlite" not in source.replace("SQLite", "")
