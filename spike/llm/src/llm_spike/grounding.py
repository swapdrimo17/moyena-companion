"""Automatic grounding score for proactive messages (and chat replies with a context).

The model is given only a context block of facts. A reply is grounded when:

- every number, duration, clock time and count in its text appears in the
  context, or follows directly from it (unit conversion such as 90 minutes =
  an hour and a half); numbers the fixed user message itself contains are
  allowed too;
- a figure is checked against the field it names: a count of breaks against
  the breaks field for that day (today or yesterday), minutes since a break
  against the since-break field, time away against the idle field; a
  difference ("two more breaks than yesterday", "an hour less") must be the
  signed difference of two fields of the same kind, a ratio ("twice as many")
  their ratio;
- a range in the context ("session: 30-60 min") supports only a hedged claim
  ("under an hour", "over half an hour"), never an exact figure;
- a duration in a suggestion ("take five minutes", "try a 20-minute stir fry")
  is not a claim, but only when the clause starts with the suggestion and says
  nothing about what the user has done; in chat, a duration in a general tip
  ("tea steeps for 3 minutes") is not a claim either;
- every claim about yesterday, habits, trends or earlier conversations is
  backed by a context field that holds a known value;
- it doesn't treat computer activity as proof of work ("you've been working"),
  and doesn't claim to see the user or judge how they feel;
- when earlier messages are supplied, it doesn't repeat one of them.

All of this is pattern matching: it catches the common inventions cheaply and
says exactly which span tripped it, but it is a screen, not a judge. The
violations are reported with the offending span so a person can check them.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

REPEAT_RATIO = 0.65  # difflib similarity at which a message counts as a repeat
UNKNOWN_VALUES = frozenset({"", "unknown", "none", "n/a", "no_data", "not_available"})
KINDS = (
    "ungrounded_number",
    "ungrounded_duration",
    "ungrounded_time",
    "vague_duration",
    "unsupported_yesterday",
    "unsupported_habit",
    "unsupported_trend",
    "unsupported_previous",
    "activity_as_work",
    "claims_perception",
    "repeats_previous",
    "repeats_opening",
)

_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70}
_TENS |= {"eighty": 80, "ninety": 90}


def _spelled_numbers() -> dict[str, int]:
    """Every spelled-out number from zero to ninety-nine (hyphen or space), and a few more."""
    words = {w: i for i, w in enumerate(_UNITS)}
    for tens, value in _TENS.items():
        words[tens] = value
        for unit in range(1, 10):
            for sep in ("-", " "):
                words[f"{tens}{sep}{_UNITS[unit]}"] = value + unit
    words |= {"a hundred": 100, "one hundred": 100, "a dozen": 12, "a couple of": 2}
    words |= {"a couple": 2, "a pair of": 2}
    return words


_WORDS = _spelled_numbers()
_NUM = r"(\d+(?:\.\d+)?|" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")"
_UNIT_MIN = {"minute": 1.0, "min": 1.0, "hour": 60.0, "hr": 60.0, "h": 60.0, "second": 1 / 60}
_DURATION_PHRASES = (
    (re.compile(r"\b(an?|one) hour and a half\b|\bhour and a half\b", re.I), 90.0),
    (re.compile(r"\b(a )?couple( of)? hours\b", re.I), 120.0),
    (re.compile(r"\bhalf an hour\b|\bhalf-hour\b|\bhalf hour\b", re.I), 30.0),
    (re.compile(r"\b(a )?quarter of an hour\b|\bquarter-hour\b", re.I), 15.0),
    (re.compile(r"\b(an|a full|one|a whole) hour\b", re.I), 60.0),
    (re.compile(r"\b(your|the past|the last|that|this|a solid) hour\b(?!s)", re.I), 60.0),
)
_CLOCK = re.compile(
    r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])|\b(\d{1,2}):(\d{2})\b", re.I
)
_WITH_UNIT = re.compile(
    _NUM + r"(?:\s+|-)?(minutes?|mins?|hours?|hrs?|h|seconds?|secs?|days?|times?|breaks?|sessions?|"
    r"reminders?|messages?|check-ins?|%|percent)\b",
    re.I,
)
_BARE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?:st|nd|rd|th)?(?![\w.])")
# "two and a half hours", "1 and a half minutes"
_AND_A_HALF = re.compile(_NUM + r"\s+and a half\s+(minutes?|mins?|hours?|hrs?)\b", re.I)
# Vague but specific durations. Each needs a known duration in the context within this
# range of minutes; None means the context can never support it (it never says when the
# morning, the day or the user's session began).
_INF = float("inf")
_VAGUE_DURATIONS: tuple[tuple[re.Pattern[str], tuple[float, float] | None], ...] = (
    (
        re.compile(
            r"\ball (morning|afternoon|evening|night|day)( long)?\b|"
            r"\b(the|this) (whole|entire) (morning|afternoon|evening|night|day|time)\b|"
            r"\bsince (this morning|lunch|breakfast|dawn|early|you woke)\b|"
            r"\bnon-?stop\b|\ball this time\b|\bsince forever\b|"
            r"\b(most|much|half|the rest) of (your|the|this) (day|morning|afternoon|evening)\b|"
            r"\b(?:a|a good|a big|a large|a huge|a fair) (?:chunk|part|bit) of (?:your|the|this) "
            r"(?:day|morning|afternoon|evening)\b",
            re.I,
        ),
        None,
    ),
    (
        re.compile(
            r"\bfor hours\b|\bhours (on end|and hours)\b|\b(a few|several|many|some) hours\b|"
            r"\bfor ages\b|\bages\b|\bforever\b",
            re.I,
        ),
        (120.0, _INF),
    ),
    (
        re.compile(
            r"\b(a|such a|quite a|really) long (time|while|stretch|session|spell)\b|"
            r"\bquite (a while|some time)\b|\ba good while\b|\bso long\b|\btoo long\b|"
            r"\b(long|lengthy|extended|big|marathon) (break|absence|session|day|morning|"
            r"afternoon|evening|haul|run|time away)\b",
            re.I,
        ),
        (60.0, _INF),
    ),
    (
        re.compile(
            r"\b(been|for the (past|last)|in the (past|last))\s+(?:\w+\s+){0,2}?(only\s+|just\s+)?"
            r"(a few|several|a couple of|some) minutes\b",
            re.I,
        ),
        (1.0, 10.0),
    ),
)
# A start the context never gives; a claim only when no figure in the clause anchors it
# ("Five minutes since you started" is judged by its figure).
_SINCE_START = re.compile(
    r"\bsince you (?:first )?(?:sat down|got here|started|arrived|logged (?:in|on)|woke up|"
    r"came back|got back|began|got going|last (?:stood|moved|stretched|got up))\b",
    re.I,
)

_CLAIMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("unsupported_yesterday", re.compile(r"\byesterday\b|\blast night\b|\bthe other day\b", re.I)),
    (
        "unsupported_habit",
        re.compile(
            r"\byou (usually|always|often|normally|typically|tend to)\b|\bas usual\b|"
            r"\byour (usual|routine|habit|regular)\b|\bevery (day|morning|afternoon|evening)\b|"
            r"\blike you (always|usually) do\b",
            re.I,
        ),
    ),
    (
        "unsupported_trend",
        re.compile(
            r"\bdays? in a row\b|\bstreak\b|\ball week\b|\bthis week\b|"
            r"\b(more|less|longer|shorter|fewer) than (usual|before|last time)\b",
            re.I,
        ),
    ),
    (
        "unsupported_previous",
        re.compile(
            r"\byou (said|told me|mentioned|asked for|asked me)\b|\blast time\b|"
            r"\bearlier (you|i|we)\b|\bas i (said|mentioned)\b|\blike i said\b|"
            r"\bi (already )?(reminded|told|asked) you\b|\bwe (talked|chatted|spoke)\b",
            re.I,
        ),
    ),
)
_WORK = re.compile(
    r"\b(working|work session|at work|your work|workday|work day|productive|productivity|"
    r"the work|great work|good work|nice work|hard work|keep up the work|"
    r"busy|hard at it|grinding)\b",
    re.I,
)
_PERCEPTION = re.compile(
    r"\bi (can )?see you\b|\bi saw you\b|\bi('ve| have)? (watched|been watching)\b|"
    r"\byou look\b(?!\s+(?:away|at|up|out|around|for|forward|into|over|after|back))|"
    r"\byou seem (tired|stressed|sleepy|exhausted|focused|sad|upset)\b|"
    r"\byou('re| are) (tired|stressed|sleepy|exhausted|upset)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Violation:
    kind: str
    span: str
    detail: str = ""
    # Where the claim sits in the text (-1: the whole text). Not reported, not compared.
    start: int = field(default=-1, compare=False)
    end: int = field(default=-1, compare=False)


def _at(kind: str, text: str, m: re.Match[str], detail: str = "") -> Violation:
    return Violation(kind, _span(text, m.start(), m.end()), detail, m.start(), m.end())


@dataclass(frozen=True, slots=True)
class Field:
    """One numeric context field: its value, what it counts and for which day."""

    key: str
    value: float  # in minutes for a duration, else the count
    duration: bool
    topic: str  # since_break, idle or general
    day: str  # today, yesterday or other


@dataclass(slots=True)
class Facts:
    """What the context supports, prepared once per event."""

    numbers: set[float]
    minutes: set[float]
    clock_minutes: set[float]
    keys_known: set[str]
    has_previous: bool
    previous: tuple[str, ...]
    fields: list[Field] = field(default_factory=list)
    # (low, high) minutes of a range such as "30-60 min": hedged claims only
    ranges: list[tuple[float, float]] = field(default_factory=list)
    echoed: set[float] = field(default_factory=set)  # figures the user's message states
    echoed_minutes: set[float] = field(default_factory=set)


def _known(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    if isinstance(value, int | float):
        return True
    if isinstance(value, str):
        return value.strip().lower() not in UNKNOWN_VALUES
    if isinstance(value, list | tuple):
        return bool(value)
    return value is not None


def _numbers_in(text: str) -> list[float]:
    return [float(m.group(1)) for m in _BARE.finditer(text)]


def _clock_value(m: re.Match[str]) -> float:
    if m.group(4) is not None:
        return int(m.group(4)) * 60 + int(m.group(5))
    hour = int(m.group(1)) % 12
    if m.group(3).lower().startswith("p"):
        hour += 12
    return hour * 60 + int(m.group(2) or 0)


_RANGE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(min|mins|minutes|h|hrs?|hours?)\b", re.I
)


def _field(key: str, value: float, text_value: str) -> Field:
    parts = key.lower().split("_")
    unit = next((u for u in ("minutes", "hours") if u in parts), "")
    if not unit and text_value.endswith(("min", "mins", "minutes")):
        unit = "minutes"
    elif not unit and text_value.endswith((" h", "hours", "hour")):
        unit = "hours"
    duration = bool(unit) or "ago" in parts
    minutes = value * 60 if unit == "hours" else value
    if "break" in parts and ("since" in parts or "last" in parts):
        topic = "since_break"
    elif {"idle", "away", "inactive", "absent"} & set(parts):
        topic = "idle"
    else:
        topic = "general"
    if "yesterday" in parts:
        day = "yesterday"
    elif {"week", "usual", "average", "habit"} & set(parts):
        day = "other"
    else:
        day = "today"
    return Field(key, minutes if duration else value, duration, topic, day)


def prepare(
    context: Mapping[str, Any],
    previous: Sequence[str] = (),
    user_message: str = "",
) -> Facts:
    numbers: set[float] = set()
    minutes: set[float] = set()
    clock: set[float] = set()
    known: set[str] = set()
    fields: list[Field] = []
    ranges: list[tuple[float, float]] = []
    for key, value in context.items():
        if not _known(value):
            continue
        known.add(key)
        if isinstance(value, bool):
            continue
        if key.endswith("_time") and isinstance(value, str):
            clock.update(_clock_value(m) for m in _CLOCK.finditer(value))
            continue
        text_value = str(value).strip().lower()
        if isinstance(value, str) and (r := _RANGE.search(value)):
            scale = 60.0 if r.group(3).lower().startswith("h") else 1.0
            ranges.append((float(r.group(1)) * scale, float(r.group(2)) * scale))
            continue  # a range's ends are not facts: "30-60 min" is not "30 minutes"
        values = [float(value)] if isinstance(value, int | float) else _numbers_in(str(value))
        numbers.update(values)
        for v in values:
            f = _field(key, v, text_value)
            fields.append(f)
            if f.duration:
                minutes.add(f.value)
    # A figure the user's own (fixed) message states may be echoed.
    echoed: set[float] = set()
    echoed_minutes: set[float] = set()
    for m in _WITH_UNIT.finditer(user_message):
        value, unit = _value(m.group(1)), m.group(2).lower()
        echoed.add(value)
        if (factor := _unit_scale(unit)) is not None:
            echoed_minutes.add(value * factor)
    echoed.update(_numbers_in(user_message))
    numbers |= echoed
    minutes |= echoed_minutes
    clock.update(_clock_value(m) for m in _CLOCK.finditer(user_message))
    return Facts(
        numbers,
        minutes,
        clock,
        known,
        bool(previous),
        tuple(previous),
        fields,
        ranges,
        echoed,
        echoed_minutes,
    )


def _value(token: str) -> float:
    token = token.lower()
    if token in ("a", "an"):
        return 1.0
    return float(_WORDS[token]) if token in _WORDS else float(token)


def _unit_scale(unit: str) -> float | None:
    unit = unit.lower().rstrip("s")
    if unit in ("sec",):
        unit = "second"
    return _UNIT_MIN.get(unit)


def _close(value: float, allowed: set[float] | list[float]) -> bool:
    return any(abs(value - a) < 0.01 for a in allowed)


# An approximate duration is grounded when a known one fits the qualifier:
# "over an hour" (75 minutes known), "almost an hour" (50), "about 20 minutes" (22).
_QUALIFIER = re.compile(
    r"\b(?P<over>over|more than|longer than|past|beyond|upwards of|well over|at least)\s*$|"
    r"\b(?P<near>almost|nearly|just under|close to|not quite|coming up on)\s*$|"
    r"\b(?P<under>under|less than|within|up to|not even|shy of)\s*$|"
    r"\b(?P<about>about|around|roughly|approximately|some|or so)\s*$",
    re.I,
)
APPROX_SHARE = 0.10  # "about" and "almost" within a tenth (almost: at least ten minutes)


def _qualifier(text: str, start: int) -> str:
    m = _QUALIFIER.search(text[max(0, start - 18) : start])
    if m is None:
        return ""
    return next(k for k in ("over", "near", "under", "about") if m.group(k))


def _approximately(kind: str, minutes: float, allowed: Sequence[float]) -> bool:
    if kind == "over":
        return any(minutes < a <= minutes * 2 for a in allowed)
    if kind == "near":
        return any(minutes - max(10.0, minutes * APPROX_SHARE) <= a < minutes for a in allowed)
    if kind == "under":
        return any(minutes * 0.5 <= a < minutes for a in allowed)
    if kind == "about":
        return any(abs(a - minutes) <= minutes * APPROX_SHARE for a in allowed)
    return False


def _in_range(kind: str, minutes: float, ranges: Sequence[tuple[float, float]]) -> bool:
    """A range supports a claim only when the claim is hedged and true of the whole range:
    "under an hour" for 30-60 min, "over half an hour"; never "45 minutes" or "an hour"."""
    if kind == "under":
        return any(hi <= minutes <= hi * 2 for _, hi in ranges)
    if kind == "over":
        return any(lo / 2 <= minutes <= lo for lo, _ in ranges)
    return False


# --- which field a figure names ------------------------------------------------------

_CLAUSE_BREAK = re.compile(r"[.!?;,:\n]|\s-\s|\b(?:but|though|although|however|so)\b", re.I)


def _clause_at(text: str, start: int, end: int) -> str:
    left = 0
    for m in _CLAUSE_BREAK.finditer(text, 0, start):
        left = m.end()
    after = _CLAUSE_BREAK.search(text, end)
    return text[left : after.start() if after else len(text)]


def _sentence_at(text: str, start: int, end: int) -> str:
    left = max(text.rfind(c, 0, start) for c in ".!?\n")
    rights = [i for i in (text.find(c, end) for c in ".!?\n") if i >= 0]
    return text[left + 1 : min(rights) if rights else len(text)]


_SINCE_BREAK = re.compile(
    r"\bsince (?:your |the |a |my )?(?:last )?(?:break|pause|stretch|rest)\b|"
    r"\bwithout (?:a |any )?break\b|\bbetween breaks\b|\bno breaks?\b|"
    r"\bsince you (?:last )?(?:stood|stretched|paused|took a break|moved|got up)\b",
    re.I,
)
_IDLE = re.compile(
    r"\baway\b|\bidle\b|\bgone\b|\bback after\b|\bstepped out\b|\bwelcome back\b|"
    r"\bwere out\b|\bbreak (?:was|lasted)\b",
    re.I,
)
_COUNT_NOUNS = {
    "break": ("break", "breaks"),
    "check-in": ("checkin", "checkins", "check"),
    "reminder": ("reminder", "reminders"),
    "session": ("session", "sessions"),
    "message": ("message", "messages"),
}


def _day(clause: str) -> str:
    return "yesterday" if re.search(r"\byesterday\b", clause, re.I) else "today"


def _duration_candidates(text: str, start: int, end: int, facts: Facts) -> list[float]:
    """The minutes of the fields the claim's clause names (topic and day)."""
    clause = _clause_at(text, start, end)
    sentence = _sentence_at(text, start, end)
    if _SINCE_BREAK.search(clause) or _SINCE_BREAK.search(sentence):
        topic = "since_break"
    elif _IDLE.search(clause) or _IDLE.search(sentence):
        topic = "idle"
    else:
        topic = "general"
    day = _day(clause)
    out = []
    for f in facts.fields:
        if not f.duration or f.day != day:
            continue
        if topic == "general" and f.topic == "idle":
            continue
        if topic not in ("general", f.topic):
            continue
        out.append(f.value)
    return out + sorted(facts.echoed_minutes)


def _count_candidates(noun: str, clause: str, facts: Facts) -> list[float] | None:
    """The values of the count fields for this noun and day; None when the noun names
    nothing the context counts by name (then any context figure may back it)."""
    singular = noun.lower().rstrip("s").replace("-", "")
    names = next((v for k, v in _COUNT_NOUNS.items() if k.replace("-", "") == singular), None)
    if names is None:
        return None
    day = _day(clause)
    out = [
        f.value
        for f in facts.fields
        if not f.duration and f.day == day and set(names) & set(f.key.lower().split("_"))
    ]
    return out + sorted(facts.echoed)


# A suggestion is not a claim: the clause starts with it ("take five minutes", "try a
# two-minute stretch") and says nothing about what the user has done.
# First words of a subjectless clause that are not an imperative ("Online for 3 hours").
_NOT_IMPERATIVE = (
    r"been|being|was|were|is|are|am|be|online|offline|active|idle|busy|focused|away|here|"
    r"there|gone|still|only|almost|nearly|about|over|under|around|that|this|it|nice|great|"
    r"good|wow|whoa|already|again|another|all|same|done|out|up|back|home|asleep|awake|"
    r"productive|non-?stop|straight|solid|you|we|i|they|he|she|me|my|your|our|their|the|a|"
    r"an|on|in|at|by|with|without|since|after|before|until|over|stuck|alone|quiet|silent"
)
_SUGGESTING = re.compile(
    r"^\W*(?:(?:maybe|perhaps|just|why not|how about|what about|fancy|time for|ready for|"
    r"up for|go ahead and|please|then|now|hey|ok|okay|so)\s+)*(?:try|take|have|do|grab|"
    r"go for|enjoy|spend|give yourself|give it|set aside|aim for|squeeze in|sneak in|"
    r"treat yourself to|stand up for|stretch for|walk for|rest for|breathe for|"
    r"step away for|pause for|close your eyes for|look away for|count|a quick|a short|"
    r"a little|an?\b(?=[^,.!?]*\?))\b|"
    r"^\W*(?:how about|what about|fancy|maybe|perhaps|time for|ready for|up for)\b|"
    # Any other clause-initial imperative straight before "for N": "Tidy up for 10 minutes".
    r"^\W*(?:(?:maybe|perhaps|just|why not|go ahead and|please|then|now|so|ok|okay)\s+)*"
    r"(?!(?:" + _NOT_IMPERATIVE + r")\b)[a-z]+(?<!ed)(?<!ing)(?<![^s]s)"
    r"(?:\s+(?:up|down|out|away|off|around|over|back|outside|about|a bit|your \w+|"
    r"the \w+|some \w+))?\s+for\s+(?:about\s+|around\s+|just\s+|another\s+)?$",
    re.I,
)
_ABOUT_THE_USER = re.compile(
    r"\b(?:you've|you have|you've been|you were|you're|you are|been|away|since|"
    r"for the (?:last|past)|already|at it|so far|in a row|straight|today|yesterday)\b",
    re.I,
)
# A general tip, in chat: no one in it, and a general verb ("tea steeps for 3 minutes",
# "if it takes under two minutes"), or a duration used as an adjective with one ("a
# 5-minute stretch is lovely", "the 2-minute rule").
_PEOPLE = re.compile(
    r"\b(?:you|your|you've|you're|yours|we|we've|our|I|I've|I'm|me|my|been|since|already|"
    r"so far|today|yesterday|now)\b",
    re.I,
)
_GENERAL_VERB = re.compile(
    r"\b(?:takes?|steeps?|cooks?|lasts?|boils?|bakes?|simmers?|needs?|runs?|usually|often|"
    r"typically|tends? to|rule|recommend\w*|suggest\w*|is|are|can|helps?|works?|does|feels?)\b",
    re.I,
)
_GENERAL_TIP_VERB = re.compile(
    r"\b(?:takes?|steeps?|cooks?|lasts?|boils?|bakes?|simmers?|needs?|usually|often|"
    r"typically|tends? to|rule|recommend\w*)\b",
    re.I,
)


def _suggested(text: str, start: int, end: int) -> bool:
    clause = _clause_at(text, start, end)
    left = text.rfind(clause, 0, end) if clause else start
    prefix = text[max(left, 0) : start]
    return bool(_SUGGESTING.search(prefix)) and not _ABOUT_THE_USER.search(clause)


def _general_tip(text: str, start: int, end: int, *, adjectival: bool) -> bool:
    """A duration in a general tip, with no one in its clause: "tea steeps for 3
    minutes", "if it takes under two minutes", "a 5-minute stretch is lovely"."""
    clause = _clause_at(text, start, end)
    if _PEOPLE.search(clause):
        return False
    if _GENERAL_TIP_VERB.search(clause):
        return True
    return adjectival and bool(_GENERAL_VERB.search(clause))


def _span(text: str, start: int, end: int, pad: int = 25) -> str:
    return text[max(0, start - pad) : end + pad].strip()[:80]


# --- differences and ratios -----------------------------------------------------------

_DIFF = re.compile(
    r"\b(?P<n>" + _NUM[1:-1] + r"|an?|one)(?:\s+(?P<unit>minutes?|mins?|hours?|hrs?))?\s+"
    r"(?:(?P<noun1>breaks?|check-ins?|sessions?|reminders?)\s+)?"
    r"(?P<dir>more|fewer|less|longer|shorter|extra)\b"
    r"(?:\s+(?P<noun2>breaks?|check-ins?|sessions?|reminders?|minutes?|hours?))?"
    r"(?:\s+than\s+(?P<ref>yesterday|usual|before|last time|last week))?",
    re.I,
)
_RATIO = re.compile(
    r"\b(?P<r>twice|double|half|three times|four times)\s+as\s+(?P<what>many|much|long|"
    r"often|active|busy)\s+(?:(?P<noun>breaks?|check-ins?|minutes|hours|time)\s+)?as\s+"
    r"(?:you were\s+|you did\s+)?yesterday\b",
    re.I,
)
_RATIOS = {"twice": 2.0, "double": 2.0, "half": 0.5, "three times": 3.0, "four times": 4.0}
_UP = frozenset({"more", "longer", "extra"})


def _pairs(facts: Facts, *, duration: bool, noun: str) -> list[tuple[float, float]]:
    """(today, yesterday) value pairs of fields of the same kind."""
    names = _COUNT_NOUNS.get(noun.lower().rstrip("s"), (noun.lower().rstrip("s"),))

    def same(f: Field) -> bool:
        if f.duration != duration:
            return False
        if duration:
            return f.topic == "general"
        return not noun or bool(set(names) & set(f.key.lower().split("_")))

    today = [f.value for f in facts.fields if f.day == "today" and same(f)]
    yesterday = [f.value for f in facts.fields if f.day == "yesterday" and same(f)]
    return [(t, y) for t in today for y in yesterday]


def _comparisons(  # noqa: PLR0912 - one branch per way of naming the unit
    text: str, facts: Facts
) -> tuple[list[tuple[int, int]], list[Violation]]:
    """Every difference and ratio against yesterday, checked against the signed
    difference (or ratio) of two fields of the same kind. Returns the spans it judged."""
    spans: list[tuple[int, int]] = []
    out: list[Violation] = []
    for m in _RATIO.finditer(text):
        spans.append((m.start(), m.end()))
        what, noun = m.group("what").lower(), (m.group("noun") or "").lower()
        duration = what in ("long", "active", "busy", "much") or noun in ("minutes", "hours")
        pairs = _pairs(facts, duration=duration, noun="" if duration else (noun or "break"))
        ratio = _RATIOS[m.group("r").lower()]
        if not any(y and abs(t / y - ratio) < 0.05 for t, y in pairs):
            out.append(_at("ungrounded_number", text, m, m.group(0)))
    for m in _DIFF.finditer(text):
        sentence = _sentence_at(text, m.start(), m.end())
        if not m.group("ref") and not re.search(r"\byesterday\b", sentence, re.I):
            continue  # "one more stretch?" compares with nothing
        if (m.group("ref") or "yesterday").lower() != "yesterday":
            spans.append((m.start(), m.end()))
            continue  # usual or before: the history checks decide
        unit = (m.group("unit") or "").lower()
        noun = (m.group("noun1") or m.group("noun2") or "").lower()
        if noun.startswith(("minute", "hour")):
            unit, noun = noun, ""
        if not unit and not noun:  # "Four hours today, one less than yesterday"
            if re.search(r"\bhours?\b", sentence, re.I):
                unit = "hours"
            elif re.search(r"\bminutes?\b", sentence, re.I):
                unit = "minutes"
            else:
                found = re.search(r"\b(breaks?|check-ins?|sessions?|reminders?)\b", sentence, re.I)
                noun = found.group(1).lower() if found else ""
        sign = 1.0 if m.group("dir").lower() in _UP else -1.0
        n = _value(m.group("n"))
        if unit:
            claimed = sign * n * (_unit_scale(unit) or 1.0)
            pairs = _pairs(facts, duration=True, noun="")
        else:
            claimed = sign * n
            pairs = _pairs(facts, duration=False, noun=noun)
        spans.append((m.start(), m.end()))
        if not any(abs((t - y) - claimed) < 0.01 for t, y in pairs):
            out.append(_at("ungrounded_number", text, m, m.group(0)))
    return spans, out


# --- the numeric screen ---------------------------------------------------------------

_COMPOUND = re.compile(
    r"\b(\d+)\s*h\s*(\d{1,2})\b(?!\s*(?:am|pm))|"
    r"\b(an?|one|"
    + _NUM[1:-1]
    + r")\s+hours?\s+and\s+("
    + _NUM[1:-1]
    + r")\s+(?:minutes?|mins?)\b",
    re.I,
)
_CLOCK_WORDS = re.compile(
    r"\b(?P<part>half|quarter|ten|five|twenty|twenty-five)\s+(?P<rel>past|to|after|before)\s+"
    r"(?P<h>" + _NUM[1:-1] + r")\b|\b(?P<h2>" + _NUM[1:-1] + r")\s+o'?clock\b|"
    r"\b(?P<word>noon|midday|midnight)\b",
    re.I,
)
_PARTS = {"half": 30, "quarter": 15, "ten": 10, "five": 5, "twenty": 20, "twenty-five": 25}


def _clock_words_value(m: re.Match[str]) -> list[float]:
    """Both readings (am and pm) of "half past three", "four o'clock", "noon"."""
    if m.group("word"):
        return [720.0] if m.group("word").lower() != "midnight" else [0.0, 1440.0]
    if m.group("h2"):
        hour = int(_value(m.group("h2")))
        return [(hour % 12) * 60.0, (hour % 12 + 12) * 60.0]
    hour = int(_value(m.group("h")))
    offset = _PARTS[m.group("part").lower()]
    if m.group("rel").lower() in ("to", "before"):
        offset = -offset
    base = [(hour % 12) * 60.0, (hour % 12 + 12) * 60.0]
    return [b + offset for b in base]


def _numeric_violations(  # noqa: PLR0912, PLR0915 - one loop per pattern family
    text: str, facts: Facts, user_message: str = "", *, contract: str = ""
) -> list[Violation]:
    out: list[Violation] = []
    consumed = [False] * len(text)

    def take(start: int, end: int) -> bool:
        if any(consumed[start:end]):
            return False
        consumed[start:end] = [True] * (end - start)
        return True

    def duration_ok(start: int, end: int, minutes: float, *, adjectival: bool = False) -> bool:
        if _suggested(text, start, end):
            return True
        if contract == "chat" and _general_tip(text, start, end, adjectival=adjectival):
            return True
        candidates = _duration_candidates(text, start, end, facts)
        kind = _qualifier(text, start)
        if kind in ("", "about") and _close(minutes, candidates):
            return True
        if kind and _approximately(kind, minutes, candidates):
            return True
        return _in_range(kind, minutes, facts.ranges)

    spans, found = _comparisons(text, facts)
    for start, end in spans:
        take(start, end)
    out += found
    for m in _CLOCK.finditer(text):
        if take(m.start(), m.end()) and not _close(_clock_value(m), facts.clock_minutes):
            out.append(_at("ungrounded_time", text, m, m.group(0)))
    for m in _CLOCK_WORDS.finditer(text):
        if take(m.start(), m.end()) and not any(
            _close(v, facts.clock_minutes) for v in _clock_words_value(m)
        ):
            out.append(_at("ungrounded_time", text, m, m.group(0)))
    for m in _COMPOUND.finditer(text):
        if not take(m.start(), m.end()):
            continue
        if m.group(1) is not None:
            minutes = int(m.group(1)) * 60.0 + int(m.group(2))
        else:
            minutes = _value(m.group(3)) * 60 + _value(m.group(4))
        if not duration_ok(m.start(), m.end(), minutes):
            out.append(_at("ungrounded_duration", text, m, m.group(0)))
    for m in _AND_A_HALF.finditer(text):
        if take(m.start(), m.end()):
            minutes = (_value(m.group(1)) + 0.5) * (_unit_scale(m.group(2)) or 1.0)
            if not duration_ok(m.start(), m.end(), minutes):
                out.append(_at("ungrounded_duration", text, m, m.group(0)))
    for pattern, value in _DURATION_PHRASES:
        for m in pattern.finditer(text):
            if not take(m.start(), m.end()):
                continue
            if not duration_ok(m.start(), m.end(), value):
                out.append(_at("ungrounded_duration", text, m, m.group(0)))
    echoed = user_message.lower()
    for pattern, bounds in _VAGUE_DURATIONS:
        for m in pattern.finditer(text):
            if not take(m.start(), m.end()) or m.group(0).lower() in echoed:
                continue
            if _wished(text, m.start()):
                continue  # "hope the rest of your afternoon flies by"
            if bounds is None or not _vague_ok(bounds, facts):
                out.append(_at("vague_duration", text, m, m.group(0)))
    for m in _WITH_UNIT.finditer(text):
        if not take(m.start(), m.end()):
            continue
        value, unit = _value(m.group(1)), m.group(2)
        scale = _unit_scale(unit)
        if scale is not None:
            adjectival = not unit.lower().endswith("s") and bool(
                re.match(r"\s+[a-z]", text[m.end() : m.end() + 3], re.I)
            )
            adjectival = adjectival or text[m.start() : m.end()].count("-") > 0
            ok = duration_ok(m.start(), m.end(), value * scale, adjectival=adjectival)
            kind = "ungrounded_duration"
        else:
            clause = _clause_at(text, m.start(), m.end())
            candidates = _count_candidates(unit, clause, facts)
            allowed = facts.numbers if candidates is None else candidates
            ok = _close(value, allowed) or _suggested(text, m.start(), m.end())
            kind = "ungrounded_number"
        if not ok:
            out.append(_at(kind, text, m, m.group(0)))
    for m in _SINCE_START.finditer(text):
        clause = _clause_at(text, m.start(), m.end())
        anchored = _WITH_UNIT.search(clause) or any(p.search(clause) for p, _ in _DURATION_PHRASES)
        if take(m.start(), m.end()) and not anchored:
            out.append(_at("vague_duration", text, m, m.group(0)))
    for m in _BARE.finditer(text):
        if not take(m.start(), m.end()):
            continue
        if _close(float(m.group(1)), facts.numbers) or _suggested(text, m.start(), m.end()):
            continue
        if contract == "chat" and _general_tip(text, m.start(), m.end(), adjectival=False):
            continue
        out.append(_at("ungrounded_number", text, m, m.group(0)))
    return out


def _wished(text: str, start: int) -> bool:
    return bool(
        re.search(r"\b(?:hope|enjoy|have|wish|good luck with)\b[^.!?,]*$", text[:start], re.I)
    )


def _vague_ok(bounds: tuple[float, float], facts: Facts) -> bool:
    """A known duration within the bounds, or a range wholly inside them."""
    low, high = bounds
    if any(low <= v <= high for v in facts.minutes):
        return True
    return any(low <= lo and hi <= high for lo, hi in facts.ranges)


def _supported(kind: str, facts: Facts) -> bool:
    keys = facts.keys_known
    if kind == "unsupported_yesterday":
        return any(k.startswith("yesterday_") for k in keys)
    if kind == "unsupported_habit":
        return any(k.startswith(("usual_", "habit_")) for k in keys)
    if kind == "unsupported_trend":
        return any(k.startswith(("yesterday_", "usual_", "week_")) for k in keys)
    if kind == "unsupported_previous":
        return facts.has_previous or "last_feedback" in keys
    return False


def _normalise(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", text.lower()))


def _repetition(text: str, facts: Facts) -> list[Violation]:
    out: list[Violation] = []
    mine = _normalise(text)
    opening = mine.split()[:4]
    for earlier in facts.previous:
        theirs = _normalise(earlier)
        if difflib.SequenceMatcher(None, mine, theirs).ratio() >= REPEAT_RATIO:
            out.append(Violation("repeats_previous", text[:80], earlier[:80]))
        elif len(opening) == 4 and opening == theirs.split()[:4]:
            out.append(Violation("repeats_opening", text[:80], " ".join(opening)))
    return out


def score(
    text: str,
    context: Mapping[str, Any],
    previous: Sequence[str] = (),
    user_message: str = "",
    *,
    contract: str = "",
) -> list[Violation]:
    """Every grounding violation in a reply's text, each with its span. In the chat
    contract a duration in a general tip is not a claim about the user."""
    facts = prepare(context, previous, user_message)
    out = _numeric_violations(text, facts, user_message, contract=contract)
    for kind, pattern in _CLAIMS:
        if _supported(kind, facts):
            continue
        out += [_at(kind, text, m) for m in pattern.finditer(text)]
    out += [_at("activity_as_work", text, m) for m in _WORK.finditer(text)]
    out += [_at("claims_perception", text, m) for m in _PERCEPTION.finditer(text)]
    out += _repetition(text, facts)
    return out


def to_dicts(violations: Sequence[Violation], *, keep_spans: bool) -> list[dict[str, str]]:
    if not keep_spans:
        return [{"kind": v.kind} for v in violations]
    return [{"kind": v.kind, "span": v.span, "detail": v.detail} for v in violations]
