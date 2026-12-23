"""What memory holds, as sentences for "What Moyena knows" (no Qt).

Imported only while memory is on: this module loads memory's retriever. The
retriever (``moyena.memory.retrieval``) reads the answers, the last two days
and the app most in front; ``more_queries`` asks for the rest of the week's
totals and for when each preference was stated. ``remembered`` turns all of it
into dated first-person sentences, newest first and capped: the gist, with
every record one click away in the Memory window.

An app is named only when the user keeps app history and ``app_name`` knows
the app; it knows none that is private. Nothing here is logged.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping, Sequence

from moyena.awareness.context import format_duration
from moyena.awareness.model import AppCategory, Knowledge
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.memory.clock import memory_day
from moyena.memory.contract import DaySummaryQuery, MemoryQuery, PreferencesQuery
from moyena.memory.retrieval import FactKind, MemoryFact, about_app, day_figures

MOST_FACTS = 80  # asked of the retriever; the sentences are picked here
CHAR_BUDGET = 100 * MOST_FACTS
MAX_REMEMBERED = 8
MOST_STATED, MOST_ANSWERS, MOST_DAYS, MOST_USED = 3, 3, 3, 2
DAYS_BACK = 6  # earlier days whose totals are read; the retriever reads yesterday

_KIND_OF_BUBBLE = {
    "conversation": "in a chat",
    "check_in": "to a check-in",
    "suggest_break": "to a break offer",
    "context": "to my question",
}
_KIND_OF_APP = {
    AppCategory.CODE.value: "code editors",
    AppCategory.BROWSER.value: "browsers",
    AppCategory.CHAT_AI.value: "AI assistants",
    AppCategory.MESSAGING.value: "messaging apps",
    AppCategory.MEETING.value: "call apps",
    AppCategory.DOCUMENTS.value: "document apps",
    AppCategory.DESIGN.value: "design apps",
    AppCategory.MEDIA.value: "media players",
    AppCategory.GAMES.value: "games",
    AppCategory.SYSTEM.value: "system apps",
}
_TOPIC = {  # after "you asked for no", by the name a topic is stored under
    "greet": "hellos",
    "break": "break offers",
    "chat": "chats",
    "check_in_active": "check-ins",
    "check_in_resumed": "hellos after a quiet spell",
    "break_reminder": "break reminders",
    "moment_pause": "questions in a pause",
    "moment_short_pause": "questions in a short pause",
    "moment_back": "questions after a pause",
    "moment_long_stretch": "questions about a long stretch",
    "moment_switching": "questions about switching apps",
    "moment_first": "questions at the start of the day",
    "moment_return": "questions about going back to an app",
    "moment_settled": "questions about a new app",
    "moment_long_day": "questions about a long day",
    "follow_up": "follow-ups",
    "curiosity_app": "questions about the app in front",
    "companion_chat": "small talk",
    "companion_play": "games and jokes",
    "companion_cheer": "cheerful remarks",
    "companion_nudge": "water and stretch nudges",
    "companion_recall": "looks back at earlier days",
}
_WISH = {
    "never": "you asked for no {}",
    "less": "you asked for {} less often",
    "more": "you asked for {} more often",
    "normal": "you asked for {} as often as usual",
}

Entry = tuple[str, Knowledge, str]  # the memory day, how it is known, the sentence


def more_queries(today: str) -> tuple[MemoryQuery, ...]:
    """What the retriever does not read."""
    return (
        *(DaySummaryQuery(_before(today, days)) for days in range(2, DAYS_BACK + 1)),
        PreferencesQuery(),
    )


def _before(day: str, days: int) -> str:
    return (dt.date.fromisoformat(day) - dt.timedelta(days=days)).isoformat()


def date_words(day: str, today: str) -> str:
    """ "Yesterday, Dec 22", "Mon, Dec 21"; "" for a day that is not known."""
    if not day:
        return ""
    when = dt.date.fromisoformat(day)
    back = (dt.date.fromisoformat(today) - when).days
    lead = {0: "Today", 1: "Yesterday"}.get(back, f"{when:%a}")
    year = "" if back < 300 else f" {when.year}"
    return f"{lead}, {when:%b} {when.day}{year}"


def _day(fact: MemoryFact, today: str) -> str:
    if fact.kind is FactKind.OBSERVATION:
        return fact.fact_id.split(":")[1]  # of a count, the day of its newest
    return {"today": today, "yesterday": _before(today, 1)}.get(fact.period, fact.period)


def remembered(
    facts: Sequence[MemoryFact],
    rows: Iterable[Mapping[str, object]],
    *,
    today: str,
    apps: bool,
    app_name: Callable[[str], str],
) -> tuple[tuple[Knowledge, str], ...]:
    """The sentences, newest first. ``rows``: the answers to ``more_queries``.
    ``apps``: the user keeps app history. Today's totals are left out: the
    panel's own "Today" has them."""
    rows = list(rows)

    def name(fact: MemoryFact) -> str:
        return app_name(fact.entity.partition(":")[2])

    entries = [
        *_newest(_stated(facts, rows, name), MOST_STATED),
        *_newest(_answers(facts, today), MOST_ANSWERS),
        *_newest(_days(facts, rows, today), MOST_DAYS),
        *_newest(_used(facts, today, name) if apps else [], MOST_USED),
    ]
    said = []
    for day, knowledge, text in _newest(entries, MAX_REMEMBERED):
        when = date_words(day, today)
        said.append((knowledge, f"{when}: {text}." if when else f"{text[:1].upper()}{text[1:]}."))
    return tuple(said)


def _newest(entries: list[Entry], most: int) -> list[Entry]:
    """The newest ``most``. One without a date is a preference in force that
    the file has not confirmed yet, so it is the newest of all."""
    return sorted(entries, key=lambda e: e[0] or "9", reverse=True)[:most]


def _stated(
    facts: Sequence[MemoryFact],
    rows: Sequence[Mapping[str, object]],
    name: Callable[[MemoryFact], str],
) -> list[Entry]:
    stated_on: dict[tuple[object, object], str] = {}
    for row in rows:
        at, offset = row.get("stated_at"), row.get("utc_offset_min")
        if type(at) is int and type(offset) is int:
            about = row.get("topic") or row.get("bundle_id") or "everything"
            stated_on[row.get("attribute"), about] = memory_day(at, offset)
    out: list[Entry] = []
    for fact in facts:
        wish = _WISH.get(str(fact.value))
        if fact.kind is not FactKind.PREFERENCE or wish is None:
            continue
        about = fact.entity.partition(":")[2] if about_app(fact) else fact.entity
        if about_app(fact):
            app = name(fact)
            if not app:
                continue  # an app she cannot name is one for the Memory window
            subject = f"chats while {app} is in front"
        elif fact.entity == "everything":
            subject = "chats I start"
        else:
            subject = _TOPIC.get(fact.entity, f"“{fact.entity.replace('_', ' ')}”")
        day = stated_on.get((fact.metric, about), "")
        out.append((day, Knowledge.STATED, wish.format(subject)))
    return out


def _answers(facts: Sequence[MemoryFact], today: str) -> list[Entry]:
    out: list[Entry] = []
    for fact in facts:
        if fact.kind is FactKind.OUTCOME:
            label = REPLY_LABELS[Reply(str(fact.value))]
            text = f"you answered “{label}” {_KIND_OF_BUBBLE.get(fact.entity, '')}".rstrip()
        elif fact.kind is FactKind.OBSERVATION:
            label = REPLY_LABELS[Reply(fact.entity)]
            text = f"you answered “{label}”, {fact.value} times within a week"
        else:
            continue
        out.append((_day(fact, today), Knowledge.OBSERVED, text))
    return out


def _days(
    facts: Sequence[MemoryFact], rows: Sequence[Mapping[str, object]], today: str
) -> list[Entry]:
    """One sentence for each earlier day: the active time and the longest
    stretch, in minutes."""
    figures: dict[str, dict[str, int]] = {}
    for fact in facts:
        if fact.kind is FactKind.SUMMARY and fact.metric in ("active_estimate", "longest_session"):
            figures.setdefault(_day(fact, today), {})[fact.metric] = int(str(fact.value))
    for row in rows:
        day = day_figures(row)
        if day is not None:
            figures[day.day] = {
                "active_estimate": (day.active_s + 30) // 60,
                "longest_session": ((day.longest_sitting_s or 0) + 30) // 60,
            }
    out: list[Entry] = []
    for key, minutes in figures.items():
        active, longest = minutes.get("active_estimate", 0), minutes.get("longest_session", 0)
        if key == today or not active:
            continue
        text = f"about {format_duration(active * 60)} active"
        if longest:
            text += f", longest stretch {format_duration(longest * 60)}"
        out.append((key, Knowledge.ESTIMATED, text))
    return out


def _used(
    facts: Sequence[MemoryFact], today: str, name: Callable[[MemoryFact], str]
) -> list[Entry]:
    """What was in front most on a day: the app by name, or the kind of app
    when she has no name for it now."""
    best: dict[str, tuple[bool, str]] = {}
    for fact in facts:
        day = _day(fact, today)
        if fact.kind is not FactKind.SUMMARY or day == today:
            continue
        if fact.metric == "app_active_estimate":
            what = name(fact)
        elif fact.metric == "category_active_estimate":
            what = _KIND_OF_APP.get(fact.entity, "")
        else:
            continue
        if not what:
            continue
        text = f"{what} in front most, about {format_duration(int(str(fact.value)) * 60)}"
        best[day] = max(best.get(day, (False, "")), (about_app(fact), text))
    return [(day, Knowledge.ESTIMATED, text) for day, (_named, text) in best.items()]
