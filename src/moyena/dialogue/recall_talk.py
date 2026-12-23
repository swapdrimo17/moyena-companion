"""What Moyena may bring up from an earlier day (Milestone 3A).

``RecallTalk`` sits between the retriever and her bubbles. It keeps one
context of dated facts at hand, picks from it by fixed rules, and hands over
one fact at a time as ready phrases for a reviewed line
(``dialogue.recollections``). The policy asks ``ready`` before it plans such
a bubble and again just before it shows; the pacing, the silences and the
hourly caps are the policy's, and apply unchanged.

What may be brought up
* An answer the user clicked, from an earlier day of the last seven: how the
  day was, the day as weather or pace. Only the newest answer to a question,
  and none once it has been answered again today; never one from today, and
  never a no. What an app was open for is left out: the answer outlives an
  app the user makes private later.
* Yesterday's figures: active time, the longest session, the kind of app in
  front most (making, reading and writing only: naming games or messages would
  be a remark on them). They are estimates, and the phrases say "about".
* Never an app, never an inference, never a stated preference: a preference
  is kept, not mentioned.

When not
* Memory is off, without consent, unreadable, or its preferences are not
  loaded. A category the user turned off is not brought up either.
* The user stated "never", for this or for everything. "Less" halves it.
* Between midnight and 04:00, where "yesterday" would name the wrong day.
* More than ``MAX_RECALLS_PER_DAY`` a day, or two within ``APART_S``.

Nothing twice
* A fact that was said is not said again in this run, and neither is another
  answer to the same question, or the same figure, within
  ``SUBJECT_REST_DAYS`` days.
* From earlier runs memory knows the recollections that were *answered*. A
  fact from before the newest of them may have been that one, so it is left
  alone, and the same kind of recollection (an answer, a figure) waits its
  days. One answered today is this day's share.
* A bubble the user ignored or closed leaves no record, by design, so after a
  restart what it said may be brought up once more.

Nothing forgotten
* Any forget drops the whole context before the delete is even queued. It is
  read again after ``SETTLE_S``, and never while a delete is unanswered. A
  delete that could not be confirmed ends recollections for the run.

Everything is on the caller's thread and in RAM. Nothing here is logged but
the kind of an error.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from moyena.awareness.model import AppCategory, Knowledge
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.dialogue.recollections import Recollection, Shape
from moyena.memory.clock import DAY_STARTS_AT_HOUR, local_hour, memory_day
from moyena.memory.contract import (
    Category,
    ForgetEverything,
    ForgetScope,
    MemoryPort,
    MemoryState,
    PreferenceKey,
    QueryResult,
    RecentAnswersQuery,
)
from moyena.memory.recall import MAX_RECALLS_PER_DAY
from moyena.memory.retrieval import (
    ANSWERS_ASKED,
    FactKind,
    MemoryContext,
    MemoryFact,
    Purpose,
    RetrievalQuery,
    StructuredRetriever,
    about_app,
)
from moyena.memory.vocab import storable_topic
from moyena.state.schema import Topic

START_S = 30.0  # after memory is there: what a launch itself reads goes first
REFRESH_S = 600.0  # the context is read again this often
SETTLE_S = 5.0  # after a forget
RETRY_S = 60.0  # after a read that failed
DEADLINE_S = 5.0  # nobody waits for it, and a late answer would cost ten minutes
APART_S = 3 * 3600.0  # between two recollections
SUBJECT_REST_DAYS = 3  # before the same question or figure is brought up again
LOOK_BACK_DAYS = 8  # how far back an answered recollection can matter
MOST_FACTS = ANSWERS_ASKED + 16
CHAR_BUDGET = 100 * MOST_FACTS  # the facts are picked here, not cut to a prompt's size

TOPIC = storable_topic(Topic.COMPANION_RECALL)

# The two kinds of recollection, and the replies that say which one it was.
_ANSWER, _FIGURE = "answer", "figure"
_WAS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        Reply.SAME_AGAIN.value: (_ANSWER,),
        Reply.DIFFERENT.value: (_ANSWER,),
        Reply.SOUNDS_RIGHT.value: (_FIGURE,),
        Reply.NOT_QUITE.value: (_FIGURE,),
        # A stated "never", in force until the user takes it back; then it
        # says nothing about what to bring up.
        Reply.NO_RECALL.value: (),
    }
)

# The answers worth coming back to, by the question they answer. An answer is
# brought up only while its question has not been answered again today.
_QUESTIONS: tuple[frozenset[Reply], ...] = (
    frozenset({Reply.SUNNY, Reply.CLOUDY, Reply.STORMY}),
    frozenset({Reply.TORTOISE, Reply.HARE}),
    frozenset({Reply.GOING_WELL, Reply.SO_SO, Reply.BIT_TIRING}),
)
_QUESTION_OF: Mapping[str, int] = MappingProxyType(
    {reply.value: i for i, replies in enumerate(_QUESTIONS) for reply in replies}
)
_LEAST_MINUTES: Mapping[str, int] = MappingProxyType(
    {"active_estimate": 30, "longest_session": 25, "category_active_estimate": 30}
)
_FIGURE_SHAPE: Mapping[str, Shape] = MappingProxyType(
    {
        "active_estimate": Shape.ACTIVE,
        "longest_session": Shape.LONGEST,
        "category_active_estimate": Shape.KIND,
    }
)
_APPS: Mapping[str, str] = MappingProxyType(
    {
        AppCategory.CODE.value: "code editors",
        AppCategory.DOCUMENTS.value: "document apps",
        AppCategory.DESIGN.value: "design apps",
        AppCategory.BROWSER.value: "browsers",
    }
)
_LAST = 2**63  # after every answer of its day: a count does not say when in the day
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True, slots=True, repr=False)
class Candidate:
    """A fact that may be said, the day it is from, and what it is about:
    ``subject`` is the same for another answer to the same question, or the
    same figure of another day."""

    fact: MemoryFact
    recollection: Recollection
    subject: str
    day: str

    def __repr__(self) -> str:
        return f"Candidate({self.recollection.shape.value})"


def about(minutes: int) -> str:
    """An estimate as a phrase: "about 50 minutes", "about 2 and a half
    hours". Rounded to what an estimate can carry: five minutes, and half
    an hour from an hour and a half on."""
    if minutes < 55:
        return f"about {max(5, 5 * round(minutes / 5))} minutes"
    if minutes < 75:
        return "about an hour"
    halves = max(3, round(minutes / 30))
    hours, half = divmod(halves, 2)
    if half:
        return f"about {hours} and a half hours"
    return f"about {hours} hours"


def _when(period: str, today: str) -> str | None:
    """How an earlier day is said; None for today, a longer period, or a day
    a weekday would not name."""
    if period == "yesterday":
        return "yesterday"
    try:
        day = dt.date.fromisoformat(period)
    except ValueError:
        return None
    if not 1 < (dt.date.fromisoformat(today) - day).days < 7:
        return None
    return f"on {_WEEKDAYS[day.weekday()]}"


def _day_of(fact: MemoryFact, today: str) -> str:
    """The memory day a fact is from: of a count, the day of its newest."""
    if fact.kind is FactKind.OBSERVATION:
        return fact.fact_id.split(":")[1]
    if fact.period in ("today", "yesterday"):
        back = dt.timedelta(days=fact.period == "yesterday")
        return (dt.date.fromisoformat(today) - back).isoformat()
    return fact.period


@dataclass(slots=True)
class _Answers:
    """What the context says about one question: the newest answer to it, and
    the answers it has counts of. An answer she was given in two ways (in a
    bubble of her own and in a conversation) has two counts, and neither is
    the number of times it was picked."""

    newest: tuple[str, int] = ("", 0)
    replies: list[str] = field(default_factory=list)


def _answers(facts: tuple[MemoryFact, ...], today: str) -> dict[int, _Answers]:
    found: dict[int, _Answers] = {}
    for fact in facts:
        if fact.kind is FactKind.OUTCOME:
            reply, at = str(fact.value), int(fact.fact_id.split(":")[1])
        elif fact.kind is FactKind.OBSERVATION:
            reply, at = fact.entity, _LAST
        else:
            continue
        question = _QUESTION_OF.get(reply)
        if question is not None:
            known = found.setdefault(question, _Answers())
            known.newest = max(known.newest, (_day_of(fact, today), at))
            known.replies.append(reply)
    return found


Allowed = Callable[[Category], bool]


def candidate(
    fact: MemoryFact, today: str, answers: Mapping[int, _Answers], allowed: Allowed
) -> Candidate | None:
    """``fact`` as something to say, or None when it is not to be brought up."""
    if about_app(fact):
        return None
    if fact.knowledge is Knowledge.OBSERVED and allowed(Category.ANSWERS):
        if fact.kind is FactKind.OUTCOME:
            return _answer(fact, today, answers)
        if fact.kind is FactKind.OBSERVATION:
            return _repeated(fact, today, answers)
    if fact.knowledge is Knowledge.ESTIMATED and fact.kind is FactKind.SUMMARY:
        return _figure(fact, today, allowed)
    return None


def _answer(fact: MemoryFact, today: str, answers: Mapping[int, _Answers]) -> Candidate | None:
    reply, when = str(fact.value), _when(fact.period, today)
    question = _QUESTION_OF.get(reply)
    if question is None or when is None:
        return None
    day = _day_of(fact, today)
    if answers[question].newest != (day, int(fact.fact_id.split(":")[1])):
        return None  # answered again since, today or on that day
    values = {"said": REPLY_LABELS[Reply(reply)], "when": when}
    return Candidate(fact, Recollection(Shape.ANSWER, values), f"{_ANSWER}:{question}", day)


def _repeated(fact: MemoryFact, today: str, answers: Mapping[int, _Answers]) -> Candidate | None:
    question, times = _QUESTION_OF.get(fact.entity), fact.value
    if question is None or type(times) is not int or times < 2 or (fact.distinct_days or 0) < 2:
        return None
    known = answers[question]
    if known.newest[0] == today or known.replies.count(fact.entity) > 1:
        return None
    values = {"said": REPLY_LABELS[Reply(fact.entity)], "times": f"{times} times"}
    subject, day = f"{_ANSWER}:{question}", _day_of(fact, today)
    return Candidate(fact, Recollection(Shape.REPEATED, values), subject, day)


def _figure(fact: MemoryFact, today: str, allowed: Allowed) -> Candidate | None:
    shape, minutes = _FIGURE_SHAPE.get(fact.metric), fact.value
    if shape is None or fact.period != "yesterday" or type(minutes) is not int:
        return None
    needs = Category.APPS if shape is Shape.KIND else Category.ACTIVITY
    if minutes < _LEAST_MINUTES[fact.metric] or not allowed(needs):
        return None
    values = {"about": about(minutes), "when": "yesterday"}
    if shape is Shape.KIND:
        apps = _APPS.get(fact.entity)
        if apps is None:
            return None
        values["apps"] = apps
    subject, day = f"{_FIGURE}:{shape.value}", _day_of(fact, today)
    return Candidate(fact, Recollection(shape, values), subject, day)


@dataclass(slots=True)
class _Said:
    """What was said in this run: how often on the latest day, when last, in
    what shape, and which facts and subjects. Those are kept as hashes, which
    this run alone can compare: they outlive a delete, so that it does not
    make her say the same thing again, and hold nothing of what was deleted."""

    day: str = ""
    count: int = 0
    at: float | None = None
    shape: Shape | None = None
    facts: set[int] = field(default_factory=set)
    subjects: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Before:
    """The recollections answered in earlier runs: the day of the newest,
    and of the newest of each kind."""

    newest: str = ""
    kinds: Mapping[str, str] = field(default_factory=dict)


class RecallTalk:
    """See the module's docstring. ``now`` is the policy's clock and ``wall``
    the time of day. ``allowed`` says whether the user keeps a category on,
    ``enabled`` whether memory is on by their choice, and ``deleting``
    whether a delete is still unanswered. ``on_drop`` takes a recollection
    off the screen: what it was read from no longer holds."""

    def __init__(
        self,
        port: MemoryPort,
        *,
        now: Callable[[], float],
        wall: Callable[[], float],
        utc_offset_min: Callable[[], int],
        enabled: Callable[[], bool],
        allowed: Allowed,
        deleting: Callable[[], bool] = lambda: False,
        keeps_preferences: Callable[[], bool] = lambda: False,
        on_drop: Callable[[], None] = lambda: None,
    ) -> None:
        self._port = port
        self._now = now
        self._wall = wall
        self._utc_offset_min = utc_offset_min
        self._enabled = enabled
        self._allowed = allowed
        self._deleting = deleting
        self._keeps_preferences = keeps_preferences
        self._on_drop = on_drop
        self._retriever = StructuredRetriever(
            port, now=now, utc_offset_min=utc_offset_min, app_facts=False, char_budget=CHAR_BUDGET
        )
        self._said = _Said()
        self._context: MemoryContext | None = None
        self._day = ""  # the memory day the context was read on
        self._ask_at: float | None = None  # None until memory can be read
        self._serial = 0  # the request whose answer is still wanted
        self._before: _Before | None = None  # None until memory has said
        self._stopped = False
        port.add_forget_listener(self._on_forget)

    def __repr__(self) -> str:
        return f"RecallTalk(context={self._context is not None}, said={self._said.count})"

    # -- Reading ----------------------------------------------------------------------

    def tick(self) -> None:
        """From the once-a-second tick: reads the context when it is due.
        It returns at once; the answer comes through memory's callbacks."""
        self._retriever.expire()
        if not self._usable():
            self._drop()
            self._ask_at = None
            return
        today, now = self._today(), self._now()
        if self._ask_at is None:
            self._day, self._ask_at = today, now + START_S
        if today != self._day:
            self._drop()
            self._day = today
            self._ask_at = now
        if now < self._ask_at or self._deleting():
            return
        self._ask_at = now + REFRESH_S
        self._serial += 1
        serial = self._serial
        if self._before is None:
            self._ask_before(serial)
        zone = dt.timezone(dt.timedelta(minutes=self._utc_offset_min()))
        query = RetrievalQuery(
            Purpose.PROACTIVE, None, dt.datetime.fromtimestamp(self._wall(), zone), MOST_FACTS
        )
        self._retriever.context_for(
            query, deadline_s=DEADLINE_S, on_context=lambda c: self._take(serial, c)
        )

    def _ask_before(self, serial: int) -> None:
        def take(result: QueryResult) -> None:
            if serial != self._serial:
                return  # asked again with the next read
            if not result.ok:
                self._ask_at = self._now() + RETRY_S
                return
            newest, kinds = "", dict[str, str]()
            for row in result.rows:
                day, reply = str(row.get("day")), str(row.get("reply"))
                newest = max(newest, day)
                for kind in _WAS.get(reply, (_ANSWER, _FIGURE)):
                    kinds[kind] = max(kinds.get(kind, ""), day)
            self._before = _Before(newest, kinds)

        since = int(self._wall()) - LOOK_BACK_DAYS * 86400
        most = LOOK_BACK_DAYS * MAX_RECALLS_PER_DAY
        self._port.query(RecentAnswersQuery(since, TOPIC, most), take, deadline_s=DEADLINE_S)

    def _take(self, serial: int, context: MemoryContext) -> None:
        if serial != self._serial or not self._retriever.is_current(context):
            return
        self._context = context

    def _drop(self) -> None:
        """What was read is void, and what is on screen from it goes too."""
        self._serial += 1
        self._context = None
        self._on_drop()

    def answered(self) -> None:
        """The user answered something: what was read no longer has the newest
        answer to every question, so it is read again."""
        self._serial += 1
        self._context = None
        if self._ask_at is not None:
            self._ask_at = self._now() + SETTLE_S

    def _on_forget(self, scope: ForgetScope) -> None:
        self._drop()
        self._ask_at = self._now() + SETTLE_S
        if isinstance(scope, ForgetEverything):
            self._said.facts.clear()
            self._said.subjects.clear()

    def delete_failed(self) -> None:
        """A delete was asked for and could not be confirmed: what it was to
        remove may still be there, so nothing is brought up in this run."""
        self.stop()

    def stop(self) -> None:
        """Nothing more is brought up in this run."""
        self._stopped = True
        self._drop()

    def looks_back(self) -> bool:
        """Whether earlier days may still come up: not stopped, and no
        "never" stated (for the menu's own "No look-backs")."""
        return not self._stopped and self.can_stop() and "never" not in self._frequency()

    # -- What the policy asks -----------------------------------------------------------

    def ready(self) -> bool:
        """Whether there is something to bring up now."""
        return self._next() is not None

    def can_stop(self) -> bool:
        return self._enabled() and self._keeps_preferences()

    def take(self) -> Recollection | None:
        """The fact to say now, as its bubble goes up. It counts as said."""
        found = self._next()
        if found is None:
            return None
        said, today = self._said, self._today()
        said.facts.add(hash(found.fact.fact_id))
        said.count = said.count + 1 if said.day == today else 1
        said.day, said.at, said.shape = today, self._now(), found.recollection.shape
        said.subjects[hash(found.subject)] = today
        return found.recollection

    # -- Choosing -----------------------------------------------------------------------

    def _today(self) -> str:
        return memory_day(int(self._wall()), self._utc_offset_min())

    def _usable(self) -> bool:
        port = self._port
        return (
            not self._stopped
            and self._enabled()
            and port.state is MemoryState.ON
            and port.preferences_loaded
        )

    def _frequency(self) -> set[str]:
        """What the user stated about this topic, or about everything."""
        stated = self._port.stated_preferences
        keys = (
            PreferenceKey("topic", "frequency", TOPIC),
            PreferenceKey("global", "frequency"),
        )
        return {stated[key] for key in keys if key in stated}

    def _share_left(self, today: str) -> bool:
        if self._before is None or self._before.newest == today:
            return False
        stated = self._frequency()
        if "never" in stated:
            return False
        most = MAX_RECALLS_PER_DAY // 2 if "less" in stated else MAX_RECALLS_PER_DAY
        said = self._said
        if said.day == today and said.count >= most:
            return False
        return said.at is None or self._now() - said.at >= APART_S

    def _next(self) -> Candidate | None:
        context = self._context
        if context is None or not self._usable() or self._deleting():
            return None
        today = self._today()
        if today != self._day or not self._retriever.is_current(context):
            return None
        if local_hour(int(self._wall()), self._utc_offset_min()) < DAY_STARTS_AT_HOUR:
            return None
        if not self._share_left(today):
            return None
        answers = _answers(context.facts, today)
        found = [
            c
            for fact in context.facts
            if (c := candidate(fact, today, answers, self._allowed)) is not None
            and self._rested(c, today)
        ]
        if not found:
            return None
        # In the retriever's order, answers first; but not the kind of thing
        # she brought up last while there is another.
        return min(found, key=lambda c: c.recollection.shape is self._said.shape)

    def _rested(self, found: Candidate, today: str) -> bool:
        said, before = self._said, self._before
        if before is None or hash(found.fact.fact_id) in said.facts or found.day < before.newest:
            return False
        kind = found.subject.partition(":")[0]
        for said_on in (said.subjects.get(hash(found.subject)), before.kinds.get(kind)):
            if said_on is not None:
                apart = dt.date.fromisoformat(today) - dt.date.fromisoformat(said_on)
                if apart.days < SUBJECT_REST_DAYS:
                    return False
        return True
