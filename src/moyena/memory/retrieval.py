"""Retrieval: what memory hands to a conversation, as facts bound to their source.

This is the interface the conversation design defined (its sections 10 and
11): a ``MemoryRetriever`` answers a ``RetrievalQuery`` with a
``MemoryContext`` of ``MemoryFact`` items. Memory is its first real
implementation. Two fields are added to a fact: how the value is known
(``knowledge``) and the generation of the file it was read from.

Rules that hold here, whatever a later consumer does:

* Every number is computed by code and sits in a field of the fact it is
  said about. ``render`` writes one short line per fact and never a number
  the fact does not hold. No model writes SQL and none sees a row.
* The wording follows the knowledge label: stated is "You told me",
  observed is a plain count, estimated is "about". Nothing says what the
  user feels or should do.
* Stated preferences are read from the port's copy in RAM, never from a
  query, and come first. A query that fails or is late costs only the facts
  it would have brought.
* A fact about one app is built only when ``app_facts`` is on. It is off by
  default: the conversation design lists the app in front among the things
  never sent to a model, and that decision is not made here.
* Nothing forgotten comes back. A context carries its generation; one built
  across a forget is replaced by an empty one before anyone sees it.
* An ignored or dismissed bubble is no row, so it is no fact. Imported older
  counts have no dates and are never read here.

Everything runs on the caller's thread. Results arrive through the port's
callbacks; nothing here starts a thread, a timer or a connection.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import partial
from typing import Protocol

from moyena.awareness.model import Knowledge
from moyena.memory import vocab
from moyena.memory.clock import memory_day
from moyena.memory.contract import (
    AppUsageQuery,
    DaySummaryQuery,
    ForgetScope,
    MemoryPort,
    MemoryQuery,
    MemoryState,
    PreferenceKey,
    QueryResult,
    RecentAnswersQuery,
    TablePageQuery,
)
from moyena.state.schema import DecisionKind

MAX_ITEMS = 6  # facts in one context
CHAR_BUDGET = 600  # characters of all rendered lines together
MAX_SUPPORTED_ESTIMATES = 3  # per context; more would invite picking the striking one
RECALL_DAYS = 7  # answers older than this are kept but not brought up
RECALL_DEADLINE_S = 0.05  # recall into working memory
MODEL_DEADLINE_S = 0.25  # a context for the local model
ANSWERS_ASKED = 50
APP_ROWS_ASKED = 100
MAX_PENDING = 8  # requests waiting for the port at once; the oldest gives way
EVIDENCE_ANSWERS = 500
SUMMARY_PAGE = 200  # ``TablePageQuery``'s page; two pages cover a year of days

_APP = "app:"  # an entity that is one app: 'app:' and its bundle identifier
_EVERYTHING = "everything"  # the entity of a preference about no one topic
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_BUNDLE = re.compile(r"[a-z0-9][a-z0-9._-]{0,254}\Z")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_APP_NAME_MAX = 32


class Purpose(Enum):
    """Why a context is wanted, as in the conversation design."""

    CHAT = "chat"  # the user asked
    PROACTIVE = "proactive"  # the policy asked; strict deadline


class Evidence(Enum):
    """The conversation design's evidence levels that memory can give."""

    RECORDED = "recorded"  # something the user explicitly set
    OBSERVED = "observed"  # a record or a count in a stated period, computed by code
    SUPPORTED = "supported"  # a habit estimate that meets the supported minimums


class FactKind(Enum):
    OUTCOME = "outcome"  # one answer the user clicked
    PREFERENCE = "preference"
    OBSERVATION = "observation"  # a count of records
    HABIT = "habit"  # a supported estimate
    SUMMARY = "summary"  # a day's figures


def evidence_for(knowledge: Knowledge, *, supported: bool = False) -> Evidence | None:
    """The evidence level a knowledge label is passed on with, or None when
    it is never passed on: an inference below ``supported``, and unknown."""
    if knowledge is Knowledge.STATED:
        return Evidence.RECORDED
    if knowledge in (Knowledge.OBSERVED, Knowledge.ESTIMATED):
        return Evidence.OBSERVED
    if knowledge is Knowledge.INFERRED and supported:
        return Evidence.SUPPORTED
    return None


@dataclass(frozen=True, slots=True)
class RetrievalQuery:
    """What a context is for. ``event`` is the kind of the bubble being
    worded (the code's ``DecisionKind`` stands where the design wrote
    ``ProactiveEvent``): answers of that kind are the relevant ones. ``now``
    is an aware time; a naive one is read as local time, as Python does."""

    purpose: Purpose
    event: DecisionKind | None
    now: dt.datetime
    max_items: int = MAX_ITEMS


@dataclass(frozen=True, slots=True, repr=False)
class MemoryFact:
    """One thing memory knows, with everything a number is bound to.

    ``fact_id`` is stable: the table and the row, or the table, the day and
    the figure. ``value`` is computed by code. ``knowledge`` says how it is
    known and ``generation`` which file it was read from; the evidence level
    must be the one the label maps to (``evidence_for``)."""

    fact_id: str
    evidence: Evidence
    kind: FactKind
    metric: str  # 'frequency', 'choice', 'active_estimate', 'longest_session', ...
    entity: str  # a topic, a reply, a kind, a category, 'computer', 'everything', 'app:...'
    period: str  # 'current', 'today', 'yesterday', 'last_7_days' or a memory day
    value: int | str | None
    unit: str | None  # 'min', 'count', 'option'
    interval: tuple[float, float] | None = None  # SUPPORTED only
    sample_count: int | None = None  # records behind the value
    distinct_days: int | None = None
    knowledge: Knowledge = field(kw_only=True)
    generation: int = field(kw_only=True)

    def __post_init__(self) -> None:
        supported = self.evidence is Evidence.SUPPORTED
        if evidence_for(self.knowledge, supported=supported) is not self.evidence:
            raise ValueError("the evidence level does not follow from the knowledge label")

    def __repr__(self) -> str:
        # A repr can end up in a log or a failure message: never an app's identity.
        hidden = about_app(self)
        fact_id = "<app>" if hidden else self.fact_id
        entity = "<app>" if hidden else self.entity
        return (
            f"MemoryFact({fact_id!r}, {self.evidence.value}, {self.kind.value}, "
            f"metric={self.metric!r}, entity={entity!r}, period={self.period!r}, "
            f"value={self.value!r}, unit={self.unit!r}, interval={self.interval!r}, "
            f"sample_count={self.sample_count!r}, distinct_days={self.distinct_days!r}, "
            f"knowledge={self.knowledge.value}, generation={self.generation})"
        )


@dataclass(frozen=True, slots=True)
class MemoryContext:
    """The facts for one moment, in the order they should be used, and the
    generation they were read from. Empty is always a valid context."""

    facts: tuple[MemoryFact, ...] = ()
    generation: int = 0


def about_app(fact: MemoryFact) -> bool:
    """True when the fact is about one app (its entity names the app)."""
    return fact.entity.startswith(_APP)


OnContext = Callable[[MemoryContext], None]
AppName = Callable[[str], str]


class MemoryRetriever(Protocol):
    """What a conversation depends on. The design's ``context_for(query,
    deadline)`` returned the context; the port is asynchronous, so the
    context comes through ``on_context`` instead: exactly once, and empty
    when memory is off, late, failing or was forgotten meanwhile."""

    def context_for(
        self, query: RetrievalQuery, *, deadline_s: float, on_context: OnContext
    ) -> None: ...

    def is_current(self, context: MemoryContext) -> bool:
        """False once the context's generation has been forgotten."""
        ...


class NullRetriever:
    """The retriever while memory is off: an empty context, at once."""

    def context_for(
        self, query: RetrievalQuery, *, deadline_s: float, on_context: OnContext
    ) -> None:
        on_context(MemoryContext())

    def is_current(self, context: MemoryContext) -> bool:
        return not context.facts  # nothing is all it ever gave


class DerivedStore(Protocol):
    """Something built from memory's rows to find them faster: an embedding
    index, should one ever prove useful. Nothing implements this yet.

    The rule: a derived store is built only from SQLite rows, never the
    other way round. It holds nothing the rows do not hold, nothing is ever
    written back from it, and it can be thrown away and rebuilt at any time.
    ``forget`` is called with every forget scope, before the rows go, and
    must drop what it derived from them; ``revision`` is the file revision
    it was built from, so a store behind the file is known to be stale."""

    @property
    def revision(self) -> int: ...

    def rebuild(self) -> None: ...

    def forget(self, scope: ForgetScope) -> None: ...


# -- Reading rows ---------------------------------------------------------------
#
# A row is foreign data. A value is used only when it has the right type and,
# for an identifier, is in the closed vocabulary; anything else drops the row.


def _int(row: Mapping[str, object], key: str) -> int | None:
    value = row.get(key)
    return value if type(value) is int and value >= 0 else None


def _word(row: Mapping[str, object], key: str, allowed: frozenset[str]) -> str | None:
    value = row.get(key)
    return value if isinstance(value, str) and value in allowed else None


def _day(row: Mapping[str, object], key: str = "day") -> str | None:
    value = row.get(key)
    if not isinstance(value, str) or _DAY.match(value) is None:
        return None
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _days_before(day: str, days: int) -> str:
    return (dt.date.fromisoformat(day) - dt.timedelta(days=days)).isoformat()


@dataclass(frozen=True, slots=True)
class AnswerEvidence:
    """One answer the user clicked. ``outcome`` is what ``vocab.outcome_of``
    makes of the reply ('accepted', 'declined', 'snoozed'), or None when the
    reply has none or no such table exists yet; ``reply`` is always there."""

    interaction_id: int
    day: str
    at: int
    kind: str
    topic: str
    reply: str
    outcome: str | None = None
    started_by: str | None = None
    moment: str | None = None  # what prompted the bubble
    sitting_min: int | None = None  # minutes into the sitting
    mode: str | None = None


@dataclass(frozen=True, slots=True)
class DayFigures:
    """A day's summary. Every figure is an estimate; a missing one is None,
    never zero. ``first_activity_q`` and ``last_activity_q`` are minutes
    after local midnight, rounded to 15."""

    day: str
    active_s: int
    observed_s: int | None = None  # how long memory was recording
    sittings: int | None = None
    longest_sitting_s: int | None = None
    answered: int | None = None
    first_activity_q: int | None = None
    last_activity_q: int | None = None


_OUTCOMES = frozenset({"accepted", "declined", "snoozed"})


def _outcome(reply: str) -> str | None:
    outcome_of = getattr(vocab, "outcome_of", None)
    if outcome_of is None:
        return None
    try:
        outcome = outcome_of(reply)
    except Exception:
        return None
    return outcome if isinstance(outcome, str) and outcome in _OUTCOMES else None


def answer_of(row: Mapping[str, object]) -> AnswerEvidence | None:
    """An ``interaction`` row as evidence, or None when it is not one: no
    row id, no date, or a value outside the closed vocabulary."""
    row_id, day, at = _int(row, "interaction_id"), _day(row), _int(row, "at")
    kind = _word(row, "kind", vocab.KINDS)
    topic = _word(row, "topic", vocab.TOPICS)
    reply = _word(row, "reply", vocab.REPLIES)
    if row_id is None or day is None or at is None or kind is None or topic is None:
        return None
    if reply is None:
        return None
    return AnswerEvidence(
        interaction_id=row_id,
        day=day,
        at=at,
        kind=kind,
        topic=topic,
        reply=reply,
        outcome=_outcome(reply),
        started_by=_word(row, "started_by", vocab.STARTED_BY),
        moment=_word(row, "moment", vocab.MOMENTS),
        sitting_min=_int(row, "sitting_min"),
        mode=_word(row, "mode", vocab.MODES),
    )


def day_figures(row: Mapping[str, object]) -> DayFigures | None:
    """A ``day_summary`` row as figures, or None when it is not one."""
    day, active_s = _day(row), _int(row, "active_s")
    if day is None or active_s is None:
        return None
    return DayFigures(
        day=day,
        active_s=active_s,
        observed_s=_int(row, "observed_s"),
        sittings=_int(row, "sittings"),
        longest_sitting_s=_int(row, "longest_sitting_s"),
        answered=_int(row, "answered"),
        first_activity_q=_int(row, "first_activity_q"),
        last_activity_q=_int(row, "last_activity_q"),
    )


def _minutes(seconds: int) -> int:
    return (seconds + 30) // 60


# -- Building facts -------------------------------------------------------------


def _stated_facts(
    stated: Mapping[PreferenceKey, str], generation: int, *, app_facts: bool
) -> list[MemoryFact]:
    """The stated preferences as facts: what holds for everything first,
    then by topic, then (only with ``app_facts``) by app."""
    found: list[tuple[tuple[int, str, str], MemoryFact]] = []
    for key, value in stated.items():
        allowed = vocab.PREFERENCE_VALUES.get(key.attribute)
        if allowed is None or value not in allowed:
            continue
        if key.subject_kind == "global":
            rank, subject, entity = 0, "", _EVERYTHING
        elif key.subject_kind == "topic" and key.topic is not None and key.topic in vocab.TOPICS:
            rank, subject, entity = 1, f"{key.topic}:", key.topic
        elif (
            key.subject_kind == "app"
            and app_facts
            and key.bundle_id is not None
            and _BUNDLE.match(key.bundle_id) is not None
        ):
            rank, subject, entity = 2, f"{key.bundle_id}:", _APP + key.bundle_id
        else:
            continue
        fact = MemoryFact(
            fact_id=f"preference:{key.subject_kind}:{subject}{key.attribute}",
            evidence=Evidence.RECORDED,
            kind=FactKind.PREFERENCE,
            metric=key.attribute,
            entity=entity,
            period="current",
            value=value,
            unit="option",
            knowledge=Knowledge.STATED,
            generation=generation,
        )
        found.append(((rank, entity, key.attribute), fact))
    return [fact for _, fact in sorted(found, key=lambda pair: pair[0])]


def _period(day: str, today: str) -> str:
    if day == today:
        return "today"
    if day == _days_before(today, 1):
        return "yesterday"
    return day


def _answer_facts(
    answers: Sequence[AnswerEvidence], *, today: str, counts: bool, generation: int
) -> list[MemoryFact]:
    """Answers as facts, the newest first, one per reply: the one record when
    it was chosen once, a count when it was chosen more often (and every
    answer of the period was read, so that the count is the count)."""
    groups: dict[tuple[str, str], list[AnswerEvidence]] = {}
    for answer in sorted(answers, key=lambda a: (a.at, a.interaction_id), reverse=True):
        groups.setdefault((answer.kind, answer.reply), []).append(answer)
    facts: list[MemoryFact] = []
    for (kind, reply), same in groups.items():
        newest = same[0]
        if counts and len(same) > 1:
            facts.append(
                MemoryFact(
                    fact_id=f"interaction:{newest.day}:choice.{kind}.{reply}",
                    evidence=Evidence.OBSERVED,
                    kind=FactKind.OBSERVATION,
                    metric="choice",
                    entity=reply,
                    period=f"last_{RECALL_DAYS}_days",
                    value=len(same),
                    unit="count",
                    sample_count=len(same),
                    distinct_days=len({a.day for a in same}),
                    knowledge=Knowledge.OBSERVED,
                    generation=generation,
                )
            )
            continue
        facts.append(
            MemoryFact(
                fact_id=f"interaction:{newest.interaction_id}",
                evidence=Evidence.OBSERVED,
                kind=FactKind.OUTCOME,
                metric="choice",
                entity=kind,
                period=_period(newest.day, today),
                value=reply,
                unit="option",
                sample_count=1,
                distinct_days=1,
                knowledge=Knowledge.OBSERVED,
                generation=generation,
            )
        )
    return facts


def _summary_fact(
    figures: DayFigures,
    column: str,
    metric: str,
    value: int | None,
    unit: str,
    *,
    today: str,
    generation: int,
) -> MemoryFact | None:
    if not value:  # missing, or nothing to say
        return None
    return MemoryFact(
        fact_id=f"day_summary:{figures.day}:{column}",
        evidence=Evidence.OBSERVED,
        kind=FactKind.SUMMARY,
        metric=metric,
        entity="computer",
        period=_period(figures.day, today),
        value=value,
        unit=unit,
        sample_count=figures.sittings,
        distinct_days=1,
        knowledge=Knowledge.ESTIMATED,
        generation=generation,
    )


def _usage_facts(
    rows: Sequence[Mapping[str, object]], day: str, *, today: str, generation: int, app_facts: bool
) -> tuple[MemoryFact | None, MemoryFact | None]:
    """The kind of app with the most time in front on ``day`` and, only with
    ``app_facts``, the one app with the most. The identity in a row is not
    even read otherwise."""
    by_category: dict[str, list[int]] = {}
    by_app: dict[str, list[int]] = {}
    for row in rows:
        active_s = _int(row, "active_s")
        category = _word(row, "category", vocab.APP_CATEGORIES)
        if _day(row) != day or active_s is None or category is None:
            continue
        stints = _int(row, "stints") or 0
        total = by_category.setdefault(category, [0, 0])
        total[0] += active_s
        total[1] += stints
        if app_facts:
            bundle = row.get("bundle_id")
            if isinstance(bundle, str) and _BUNDLE.match(bundle) is not None:
                one = by_app.setdefault(bundle, [0, 0])
                one[0] += active_s
                one[1] += stints

    def top(totals: dict[str, list[int]], metric: str, prefix: str) -> MemoryFact | None:
        if not totals:
            return None
        name, (active_s, stints) = min(totals.items(), key=lambda item: (-item[1][0], item[0]))
        if not _minutes(active_s):
            return None
        return MemoryFact(
            fact_id=f"day_app:{day}:{metric}.{prefix}{name}",
            evidence=Evidence.OBSERVED,
            kind=FactKind.SUMMARY,
            metric=metric,
            entity=prefix + name,
            period=_period(day, today),
            value=_minutes(active_s),
            unit="min",
            sample_count=stints or None,
            distinct_days=1,
            knowledge=Knowledge.ESTIMATED,
            generation=generation,
        )

    return top(by_category, "category_active_estimate", ""), top(
        by_app, "app_active_estimate", _APP
    )


def _day_facts(
    summaries: Sequence[DayFigures],
    usage: Sequence[Mapping[str, object]],
    *,
    today: str,
    generation: int,
    app_facts: bool,
) -> list[MemoryFact]:
    """Today and yesterday: the active time of both first, then the longest
    session, the number of sessions, and what kind of app was in front."""
    rounds: list[list[MemoryFact | None]] = [[], [], [], [], []]
    for figures in summaries:
        longest = figures.longest_sitting_s
        make = partial(_summary_fact, figures, today=today, generation=generation)
        rounds[0].append(make("active_s", "active_estimate", _minutes(figures.active_s), "min"))
        rounds[1].append(
            make(
                "longest_sitting_s",
                "longest_session",
                None if longest is None else _minutes(longest),
                "min",
            )
        )
        rounds[2].append(make("sittings", "sessions", figures.sittings, "count"))
    for day in (today, _days_before(today, 1)):
        category, app = _usage_facts(
            usage, day, today=today, generation=generation, app_facts=app_facts
        )
        rounds[3].append(category)
        rounds[4].append(app)
    return [fact for facts in rounds for fact in facts if fact is not None]


# -- Wording ----------------------------------------------------------------------


def _words(ident: str) -> str:
    return ident.replace("_", " ")


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _plural(count: int, one: str) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {one}s"


def _when(period: str) -> str:
    """The lead of a line about a period. A date is said as its weekday; it
    is at most six days back, so the name is not ambiguous."""
    if period == "today":
        return "Today so far"
    if period == "yesterday":
        return "Yesterday"
    if period == "current":
        return "Now"
    if _DAY.match(period) is not None:
        try:
            return "On " + _WEEKDAYS[dt.date.fromisoformat(period).weekday()]
        except ValueError:
            return "Earlier"
    return "In the " + _words(period)  # 'last_7_days'


def _app(fact: MemoryFact, app_name: AppName | None) -> str:
    """The app as it may be said: only through ``app_name``, as one short
    line of text. Its identifier is never written."""
    if app_name is not None:
        try:
            name = " ".join(str(app_name(fact.entity[len(_APP) :])).split())[:_APP_NAME_MAX]
        except Exception:
            name = ""
        if name:
            return name
    return "one app"


def _amount(fact: MemoryFact) -> str:
    """The value with its unit; 'about' when it is an estimate."""
    about = "" if fact.knowledge is Knowledge.OBSERVED else "about "
    if fact.unit == "count" and fact.metric == "sessions" and isinstance(fact.value, int):
        return about + _plural(fact.value, "session")
    unit = "" if fact.unit is None else f" {_words(fact.unit)}"
    return f"{about}{fact.value}{unit}"


def _render_stated(fact: MemoryFact, app_name: AppName | None) -> str:
    if about_app(fact):
        subject = _app(fact, app_name)
    elif fact.entity == _EVERYTHING:
        subject = "anything"
    else:
        subject = f"'{_words(fact.entity)}'"
    # The value is the user's own word and stays in quotes: 'never' here is
    # what was chosen, not a claim that something never happens.
    return f"You told me the {_words(fact.metric)} for {subject}: '{_words(str(fact.value))}'."


def _render_outcome(fact: MemoryFact) -> str:
    when = "Earlier today" if fact.period == "today" else _when(fact.period)
    return f"{when} you chose '{_words(str(fact.value))}' ({_words(fact.entity)})."


def _render_count(fact: MemoryFact) -> str:
    times = _plural(fact.value, "time") if isinstance(fact.value, int) else str(fact.value)
    line = f"{_when(fact.period)} you chose '{_words(fact.entity)}' {times}"
    if fact.distinct_days is not None:
        line += f", on {_plural(fact.distinct_days, 'day')}"
    return line + "."


def _render_summary(fact: MemoryFact, app_name: AppName | None) -> str:
    amount = _amount(fact)
    if fact.metric == "active_estimate":
        body = f"{amount} active"
    elif fact.metric == "longest_session":
        body = f"longest session {amount}"
    elif fact.metric == "sessions":
        body = amount
    elif fact.metric == "category_active_estimate":
        body = f"{amount} with {_words(fact.entity)} apps in front"
    elif fact.metric == "app_active_estimate":
        body = f"{amount} with {_app(fact, app_name)} in front"
    else:
        body = f"{_words(fact.metric)} {amount}"
    return f"{_when(fact.period)}: {body}."


def _render_estimate(fact: MemoryFact, app_name: AppName | None) -> str:
    subject = _app(fact, app_name) if about_app(fact) else _words(fact.entity)
    line = f"It looks like {_words(fact.metric)} for {subject} is {_amount(fact)}"
    if fact.interval is not None:
        line += f" ({_number(fact.interval[0])} to {_number(fact.interval[1])})"
    if fact.sample_count is not None and fact.distinct_days is not None:
        line += (
            f", from {_plural(fact.sample_count, 'record')} on {_plural(fact.distinct_days, 'day')}"
        )
    return f"{line} ({_words(fact.period)})."


def render(fact: MemoryFact, *, app_name: AppName | None = None) -> str:
    """One short line for ``fact``, worded by how it is known. Every number
    in the line is a number the fact holds. An app is named only through
    ``app_name`` (given its bundle identifier); without it, it is "one app"."""
    if fact.knowledge is Knowledge.STATED:
        return _render_stated(fact, app_name)
    if fact.kind is FactKind.OUTCOME:
        return _render_outcome(fact)
    if fact.kind is FactKind.OBSERVATION:
        return _render_count(fact)
    if fact.kind is FactKind.SUMMARY:
        return _render_summary(fact, app_name)
    return _render_estimate(fact, app_name)


def render_lines(context: MemoryContext, *, app_name: AppName | None = None) -> tuple[str, ...]:
    """The context as lines, one per fact, in order."""
    return tuple(render(fact, app_name=app_name) for fact in context.facts)


# -- Selection ------------------------------------------------------------------


def select_facts(
    stated: Sequence[MemoryFact],
    answers: Sequence[MemoryFact],
    days: Sequence[MemoryFact],
    estimates: Sequence[MemoryFact],
    *,
    max_items: int = MAX_ITEMS,
    char_budget: int = CHAR_BUDGET,
    app_name: AppName | None = None,
) -> tuple[MemoryFact, ...]:
    """The facts for a small context, in the fixed order: stated
    preferences, answers, today and yesterday, then at most three supported
    estimates. It stops at ``max_items`` facts or at the first line that
    would take the rendered lines past ``char_budget``."""
    supported = [
        fact
        for fact in estimates
        if fact.evidence is Evidence.SUPPORTED and fact.knowledge is Knowledge.INFERRED
    ]
    chosen: list[MemoryFact] = []
    used = 0
    for fact in (*stated, *answers, *days, *supported[:MAX_SUPPORTED_ESTIMATES]):
        if len(chosen) >= max_items:
            break
        cost = len(render(fact, app_name=app_name)) + (1 if chosen else 0)  # the newline
        if used + cost > char_budget:
            break
        chosen.append(fact)
        used += cost
    return tuple(chosen)


# -- Asking the port ------------------------------------------------------------


class _Round:
    """Several queries asked together. Each answer is taken once, and
    ``on_all`` runs once: when the last one is in, or when the round is
    closed early with what has come. A query that fails, or whose answer
    ``late`` says came too late, brought nothing.

    ``on_all`` never runs inside the call that asks the port: an error in
    it belongs to whoever is called back, and is not mistaken for a port
    that failed."""

    __slots__ = ("_asking", "_left", "_on_all", "_results")

    def __init__(
        self, count: int, on_all: Callable[[tuple[QueryResult | None, ...]], None]
    ) -> None:
        self._results: list[QueryResult | None] = [None] * count
        self._left = set(range(count))
        self._on_all: Callable[[tuple[QueryResult | None, ...]], None] | None = on_all
        self._asking = False

    def ask(
        self,
        port: MemoryPort,
        asks: Sequence[MemoryQuery],
        deadline_s: float,
        late: Callable[[], bool] | None = None,
    ) -> None:
        self._asking = True
        for slot, query in enumerate(asks):
            try:
                port.query(query, partial(self._answer, slot, late), deadline_s=deadline_s)
            except Exception:
                self._take(slot, None)
        self._asking = False
        if not self._left:
            self.close()

    def _answer(self, slot: int, late: Callable[[], bool] | None, result: QueryResult) -> None:
        self._take(slot, None if late is not None and late() else result)
        if not self._left and not self._asking:
            self.close()

    def _take(self, slot: int, result: QueryResult | None) -> None:
        if self._on_all is not None and slot in self._left:
            self._left.discard(slot)
            self._results[slot] = result if result is not None and result.ok else None

    def close(self) -> None:
        on_all, self._on_all = self._on_all, None
        if on_all is not None:
            on_all(tuple(self._results))


def _all_read(result: QueryResult, asked: int) -> bool:
    return result.complete and len(result.rows) < asked


class _Request:
    __slots__ = ("due", "epoch", "generation", "on_context", "query", "round", "today")

    def __init__(
        self,
        query: RetrievalQuery,
        on_context: OnContext,
        *,
        today: str,
        generation: int,
        epoch: int,
        due: float,
    ) -> None:
        self.query = query
        self.on_context = on_context
        self.today = today
        self.generation = generation
        self.epoch = epoch
        self.due = due
        self.round: _Round | None = None


class StructuredRetriever:
    """The retriever over a ``MemoryPort``: named queries, merged, turned
    into facts and cut to a small context.

    ``now`` is a clock in seconds, used only for deadlines. ``utc_offset_min``
    is the local offset the recorders date with, so "today" here is the day
    the rows carry. ``app_facts`` lets facts about one app through and
    ``app_name`` words them; ``estimates`` is the slot for the supported
    habit estimates of a later stage (none exist in version 1).

    The port keeps the deadline of each query. Should it never answer, the
    request is ended by ``expire`` (call it from the 1-second tick) or by
    the next request, with the stated preferences and whatever came in time.
    """

    def __init__(
        self,
        port: MemoryPort,
        *,
        now: Callable[[], float],
        utc_offset_min: Callable[[], int],
        app_facts: bool = False,
        app_name: AppName | None = None,
        estimates: Callable[[RetrievalQuery], Sequence[MemoryFact]] | None = None,
        char_budget: int = CHAR_BUDGET,
    ) -> None:
        self._port = port
        self._now = now
        self._utc_offset_min = utc_offset_min
        self._app_facts = app_facts
        self._app_name = app_name if app_facts else None
        self._estimates = estimates
        self._char_budget = char_budget
        self._pending: list[_Request] = []
        self._epoch = 0  # raised by every forget: what was asked before it is void
        port.add_forget_listener(self._on_forget)

    def __repr__(self) -> str:
        return f"StructuredRetriever(pending={len(self._pending)}, app_facts={self._app_facts})"

    @property
    def pending(self) -> int:
        """Requests still waiting for the port."""
        return len(self._pending)

    def is_current(self, context: MemoryContext) -> bool:
        """False once the generation the context was built from is gone
        (memory turned off, everything forgotten). A narrower forget does
        not raise the generation: whoever keeps a context registers with
        ``MemoryPort.add_forget_listener`` and drops it there."""
        return context.generation == self._port.generation

    def render(self, fact: MemoryFact) -> str:
        """``render`` with this retriever's way of naming an app."""
        return render(fact, app_name=self._app_name)

    def context_for(
        self, query: RetrievalQuery, *, deadline_s: float, on_context: OnContext
    ) -> None:
        self.expire()
        port = self._port
        if port.state is not MemoryState.ON or query.max_items <= 0:
            on_context(self._build(query, None, "", port.generation))
            return
        at = int(query.now.timestamp())
        today = memory_day(at, self._utc_offset_min())
        request = _Request(
            query,
            on_context,
            today=today,
            generation=port.generation,
            epoch=self._epoch,
            due=self._now() + max(deadline_s, 0.0),
        )
        request.round = _Round(4, partial(self._finish, request))
        self._pending.append(request)
        while len(self._pending) > MAX_PENDING:
            self._close(self._pending[0])
        request.round.ask(
            port,
            (
                RecentAnswersQuery(since_at=at - RECALL_DAYS * 86400, limit=ANSWERS_ASKED),
                DaySummaryQuery(today),
                DaySummaryQuery(_days_before(today, 1)),
                AppUsageQuery(since_day=_days_before(today, 1), limit=APP_ROWS_ASKED),
            ),
            deadline_s,
            late=lambda: self._now() > request.due,
        )

    def expire(self) -> None:
        """End every request whose deadline has passed."""
        now = self._now()
        for request in [r for r in self._pending if now >= r.due]:
            self._close(request)

    def _on_forget(self, scope: ForgetScope) -> None:
        self._epoch += 1

    def _close(self, request: _Request) -> None:
        if request in self._pending:
            self._pending.remove(request)
        if request.round is not None:
            request.round.close()

    def _finish(self, request: _Request, results: tuple[QueryResult | None, ...]) -> None:
        if request in self._pending:
            self._pending.remove(request)
        generation = self._port.generation
        forgotten = (
            request.epoch != self._epoch
            or request.generation != generation
            or any(r is not None and r.generation != generation for r in results)
        )
        if forgotten:
            request.on_context(MemoryContext(generation=generation))
            return
        request.on_context(self._build(request.query, results, request.today, generation))

    def _build(
        self,
        query: RetrievalQuery,
        results: tuple[QueryResult | None, ...] | None,
        today: str,
        generation: int,
    ) -> MemoryContext:
        try:
            stated = _stated_facts(
                self._port.stated_preferences, generation, app_facts=self._app_facts
            )
        except Exception:
            stated = []
        answers: list[MemoryFact] = []
        days: list[MemoryFact] = []
        estimates: list[MemoryFact] = []
        if results is not None:
            # Rows and estimates are foreign data: a bad one costs its own
            # facts, never the stated preferences and never the callback.
            try:
                answers, days = self._read(query, results, today, generation)
            except Exception:
                answers, days = [], []
            try:
                estimates = self._supported(query, generation)
            except Exception:
                estimates = []
        facts = select_facts(
            stated,
            answers,
            days,
            estimates,
            max_items=query.max_items,
            char_budget=self._char_budget,
            app_name=self._app_name,
        )
        return MemoryContext(facts=facts, generation=generation)

    def _read(
        self,
        query: RetrievalQuery,
        results: tuple[QueryResult | None, ...],
        today: str,
        generation: int,
    ) -> tuple[list[MemoryFact], list[MemoryFact]]:
        recent, today_summary, yesterday_summary, usage = results
        answers: list[MemoryFact] = []
        if recent is not None:
            earliest = _days_before(today, RECALL_DAYS - 1)
            kind = None if query.event is None else query.event.value
            found = [a for a in map(answer_of, recent.rows) if a is not None]
            answers = _answer_facts(
                [
                    a
                    for a in found
                    if earliest <= a.day <= today and (kind is None or a.kind == kind)
                ],
                today=today,
                counts=_all_read(recent, ANSWERS_ASKED),
                generation=generation,
            )
        summaries: list[DayFigures] = []
        for day, result in ((today, today_summary), (_days_before(today, 1), yesterday_summary)):
            for row in () if result is None else result.rows:
                figures = day_figures(row)
                if figures is not None and figures.day == day:
                    summaries.append(figures)
                    break
        # A page cut at the limit would make a total too small: then no totals.
        rows = usage.rows if usage is not None and len(usage.rows) < APP_ROWS_ASKED else ()
        days = _day_facts(
            summaries, rows, today=today, generation=generation, app_facts=self._app_facts
        )
        return answers, days

    def _supported(self, query: RetrievalQuery, generation: int) -> list[MemoryFact]:
        if self._estimates is None:
            return []
        return [
            fact
            for fact in self._estimates(query)
            if fact.generation == generation and (self._app_facts or not about_app(fact))
        ]


# -- Evidence for habit learning --------------------------------------------------


@dataclass(frozen=True, slots=True)
class HabitEvidence:
    """What habit statistics may be computed from, and nothing else.

    ``answers`` are answers the user clicked; ``days`` are closed days'
    estimated activity. ``complete`` is False when something could not be
    read in full: then no rate or total may be computed from it."""

    generation: int
    answers: tuple[AnswerEvidence, ...] = ()
    days: tuple[DayFigures, ...] = ()
    complete: bool = False

    def rate_parts(
        self, value: str, *, kind: str | None = None, topic: str | None = None
    ) -> tuple[int, int]:
        """How many of the answered bubbles in scope had the outcome (or the
        reply) ``value``, and how many answered bubbles there were. The
        second number is the only denominator there is: nothing records a
        bubble that was shown and not answered."""
        scope = [
            a
            for a in self.answers
            if (kind is None or a.kind == kind) and (topic is None or a.topic == topic)
        ]
        return sum(1 for a in scope if value in (a.outcome, a.reply)), len(scope)


def habit_evidence(
    port: MemoryPort,
    on_result: Callable[[HabitEvidence], None],
    *,
    since_at: int,
    since_day: str,
    deadline_s: float = MODEL_DEADLINE_S,
    max_answers: int = EVIDENCE_ANSWERS,
) -> None:
    """The evidence views for habit learning, read through the port.

    ``on_result`` is called exactly once with:

    * the answers clicked since ``since_at``, each with its reply and, when
      ``vocab.outcome_of`` exists, what that reply means for a suggestion.
      A bubble that was ignored or dismissed has no row, so it is not here,
      and no figure here lets their number be worked out;
    * the estimated activity of the summarised days from ``since_day`` on
      (days still marked dirty are left out until they are recomputed).

    Never included: the counts imported from ``feedback.json``. They have no
    dates, so they are no evidence of when anything happens; the table is
    not even asked for. The denominator of any acceptance rate is answered
    bubbles only (``HabitEvidence.rate_parts``).

    When memory is off, late or failing, or a forget happens meanwhile, the
    result is empty and not ``complete``.
    """
    asked = port.generation
    max_answers = max(max_answers, 1)

    def finish(results: tuple[QueryResult | None, ...]) -> None:
        generation = port.generation
        if asked != generation or any(r is None or r.generation != generation for r in results):
            on_result(HabitEvidence(generation=generation))
            return
        recent, *pages = (r for r in results if r is not None)
        answers = sorted(
            (a for a in map(answer_of, recent.rows) if a is not None and a.at >= since_at),
            key=lambda a: (a.at, a.interaction_id),
        )
        days = {
            figures.day: figures
            for page in pages
            for row in page.rows
            if not row.get("dirty")
            and (figures := day_figures(row)) is not None
            and figures.day >= since_day
        }
        on_result(
            HabitEvidence(
                generation=generation,
                answers=tuple(answers[-max_answers:]),
                days=tuple(days[day] for day in sorted(days)),
                complete=_all_read(recent, max_answers)
                and all(page.complete for page in pages)
                and len(pages[-1].rows) < SUMMARY_PAGE,
            )
        )

    _Round(3, finish).ask(
        port,
        (
            RecentAnswersQuery(since_at=since_at, limit=max_answers),
            TablePageQuery("day_summary", offset=0, limit=SUMMARY_PAGE),
            TablePageQuery("day_summary", offset=SUMMARY_PAGE, limit=SUMMARY_PAGE),
        ),
        deadline_s,
    )
