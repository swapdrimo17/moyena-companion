"""What Moyena may bring up from an earlier day (Milestone 3A).

``RecallTalk`` sits between the retriever and her bubbles. It keeps one
context of dated facts at hand, picks from it by fixed rules, and hands over
one fact at a time as ready phrases for a reviewed line
(``dialogue.recollections``). The policy asks ``ready`` before it plans such
a bubble and again just before it shows; the pacing, the silences and the
hourly caps are the policy's, and apply unchanged.

What may be brought up
* An answer the user clicked, from an earlier day of the last seven: how the
  day was, the day as weather or pace, what an app was open for. Never one
  from today, never an answer that was a no, and none whose question has
  been answered again today.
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
* A fact that was said is not said again in this run, and neither is the same
  answer or figure within ``SUBJECT_REST_DAYS`` days.
* A shown bubble leaves no record, by design, so a new run cannot know what
  an unanswered one said. It does know that one was *answered* today; then
  this day has had its share.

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
    ForgetScope,
    MemoryPort,
    MemoryState,
    PreferenceKey,
    QueryResult,
    RecentAnswersQuery,
)
from moyena.memory.recall import MAX_RECALLS_PER_DAY, RamRecallLog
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
SUBJECT_REST_DAYS = 3  # before the same answer or figure is brought up again
MOST_FACTS = ANSWERS_ASKED + 16
CHAR_BUDGET = 100 * MOST_FACTS  # the facts are picked here, not cut to a prompt's size

TOPIC = storable_topic(Topic.COMPANION_RECALL)

# The answers worth coming back to, by the question they answer. An answer is
# brought up only while its question has not been answered again today.
_QUESTIONS: tuple[frozenset[Reply], ...] = (
    frozenset({Reply.SUNNY, Reply.CLOUDY, Reply.STORMY}),
    frozenset({Reply.TORTOISE, Reply.HARE}),
    frozenset({Reply.GOING_WELL, Reply.SO_SO, Reply.BIT_TIRING}),
    frozenset({Reply.SOMETHING_NEW, Reply.FIXING_UP, Reply.EXPLORING}),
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
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True, slots=True, repr=False)
class Candidate:
    """A fact that may be said, and what it is about: ``subject`` is the same
    for the same answer or figure of another day."""

    fact: MemoryFact
    recollection: Recollection
    subject: str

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


def _newest_day(fact: MemoryFact) -> str:
    """The day of the newest answer behind a count: its id says it."""
    return fact.fact_id.split(":")[1]


def _answered_today(facts: tuple[MemoryFact, ...], today: str) -> set[int]:
    """The questions that have been answered today."""
    found: set[int] = set()
    for fact in facts:
        if fact.kind is FactKind.OUTCOME and fact.period == "today":
            question = _QUESTION_OF.get(str(fact.value))
        elif fact.kind is FactKind.OBSERVATION and _newest_day(fact) == today:
            question = _QUESTION_OF.get(fact.entity)
        else:
            continue
        if question is not None:
            found.add(question)
    return found


Allowed = Callable[[Category], bool]


def candidate(
    fact: MemoryFact, today: str, answered: set[int], allowed: Allowed
) -> Candidate | None:
    """``fact`` as something to say, or None when it is not to be brought up."""
    if about_app(fact):
        return None
    if fact.knowledge is Knowledge.OBSERVED and allowed(Category.ANSWERS):
        if fact.kind is FactKind.OUTCOME:
            return _answer(fact, today, answered)
        if fact.kind is FactKind.OBSERVATION:
            return _repeated(fact, answered)
    if fact.knowledge is Knowledge.ESTIMATED and fact.kind is FactKind.SUMMARY:
        return _figure(fact, allowed)
    return None


def _answer(fact: MemoryFact, today: str, answered: set[int]) -> Candidate | None:
    reply, when = str(fact.value), _when(fact.period, today)
    question = _QUESTION_OF.get(reply)
    if question is None or question in answered or when is None:
        return None
    values = {"said": REPLY_LABELS[Reply(reply)], "when": when}
    return Candidate(fact, Recollection(Shape.ANSWER, values), f"answer:{reply}")


def _repeated(fact: MemoryFact, answered: set[int]) -> Candidate | None:
    question, times = _QUESTION_OF.get(fact.entity), fact.value
    if question is None or question in answered or type(times) is not int:
        return None
    if times < 2 or (fact.distinct_days or 0) < 2:
        return None
    values = {"said": REPLY_LABELS[Reply(fact.entity)], "times": f"{times} times"}
    return Candidate(fact, Recollection(Shape.REPEATED, values), f"answer:{fact.entity}")


def _figure(fact: MemoryFact, allowed: Allowed) -> Candidate | None:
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
    return Candidate(fact, Recollection(shape, values), f"figure:{shape.value}")


@dataclass(slots=True)
class _Said:
    """What was said in this run, apart from the log of facts: how often on
    the latest day, when last, in what shape, and when each subject was."""

    day: str = ""
    count: int = 0
    at: float | None = None
    shape: Shape | None = None
    subjects: dict[str, str] = field(default_factory=dict)


class RecallTalk:
    """See the module's docstring. ``now`` is the policy's clock and ``wall``
    the time of day. ``allowed`` says whether the user keeps a category on,
    ``enabled`` whether memory is on by their choice, and ``deleting``
    whether a delete is still unanswered."""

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
    ) -> None:
        self._port = port
        self._now = now
        self._wall = wall
        self._utc_offset_min = utc_offset_min
        self._enabled = enabled
        self._allowed = allowed
        self._deleting = deleting
        self._keeps_preferences = keeps_preferences
        self._retriever = StructuredRetriever(
            port, now=now, utc_offset_min=utc_offset_min, app_facts=False, char_budget=CHAR_BUDGET
        )
        self._log = RamRecallLog()
        self._said = _Said()
        self._context: MemoryContext | None = None
        self._day = ""  # the memory day the context was read on
        self._ask_at: float | None = None  # None until memory can be read
        self._serial = 0  # the request whose answer is still wanted
        # The day a recollection was answered on, as memory says at the first
        # read of this run; None until it has said.
        self._share_day: str | None = None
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
        if self._share_day is None:
            self._ask_share(serial, today)
        zone = dt.timezone(dt.timedelta(minutes=self._utc_offset_min()))
        query = RetrievalQuery(
            Purpose.PROACTIVE, None, dt.datetime.fromtimestamp(self._wall(), zone), MOST_FACTS
        )
        self._retriever.context_for(
            query, deadline_s=DEADLINE_S, on_context=lambda c: self._take(serial, c)
        )

    def _ask_share(self, serial: int, today: str) -> None:
        def take(result: QueryResult) -> None:
            if serial != self._serial:
                return  # asked again with the next read
            if not result.ok:
                self._ask_at = self._now() + RETRY_S
                return
            days = {row.get("day") for row in result.rows}
            self._share_day = today if today in days else ""

        since = int(self._wall()) - 86400
        self._port.query(RecentAnswersQuery(since, TOPIC, 5), take, deadline_s=DEADLINE_S)

    def _take(self, serial: int, context: MemoryContext) -> None:
        if serial != self._serial or not self._retriever.is_current(context):
            return
        self._context = context

    def _drop(self) -> None:
        self._serial += 1
        self._context = None

    def _on_forget(self, scope: ForgetScope) -> None:
        self._drop()
        self._ask_at = self._now() + SETTLE_S
        self._log.forget(scope)
        self._said.subjects.clear()

    def delete_failed(self) -> None:
        """A delete was asked for and could not be confirmed: what it was to
        remove may still be there, so nothing is brought up in this run."""
        self.stop()

    def stop(self) -> None:
        """Nothing more is brought up in this run."""
        self._stopped = True
        self._drop()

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
        self._log.note(found.fact.fact_id, today)
        said.count = said.count + 1 if said.day == today else 1
        said.day, said.at, said.shape = today, self._now(), found.recollection.shape
        said.subjects[found.subject] = today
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
        if self._share_day is None or self._share_day == today:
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
        answered = _answered_today(context.facts, today)
        found = [
            c
            for fact in context.facts
            if (c := candidate(fact, today, answered, self._allowed)) is not None
            and not self._log.seen(fact.fact_id)
            and self._rested(c.subject, today)
        ]
        if not found:
            return None
        # In the retriever's order, answers first; but not the kind of thing
        # she brought up last while there is another.
        return min(found, key=lambda c: c.recollection.shape is self._said.shape)

    def _rested(self, subject: str, today: str) -> bool:
        said_on = self._said.subjects.get(subject)
        if said_on is None:
            return True
        apart = dt.date.fromisoformat(today) - dt.date.fromisoformat(said_on)
        return apart.days >= SUBJECT_REST_DAYS
