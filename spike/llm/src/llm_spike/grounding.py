"""Automatic grounding score for proactive messages (and chat replies with a context).

The model is given only a context block of facts. A reply is grounded when:

- every number, duration, clock time and count in its text appears in the
  context, or follows directly from it (unit conversion such as 90 minutes =
  an hour and a half, or the difference of two figures such as today minus
  yesterday); numbers the fixed user message itself contains are allowed too;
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
import itertools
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
            r"\b(most|much|half|the rest) of (your|the|this) (day|morning|afternoon|evening)\b",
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
            r"\b(been|for the (past|last)|in the (past|last))\s+(only\s+|just\s+)?"
            r"(a few|several|a couple of|some) minutes\b",
            re.I,
        ),
        (1.0, 10.0),
    ),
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


@dataclass(slots=True)
class Facts:
    """What the context supports, prepared once per event."""

    numbers: set[float]
    minutes: set[float]
    clock_minutes: set[float]
    keys_known: set[str]
    has_previous: bool
    previous: tuple[str, ...]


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


def prepare(
    context: Mapping[str, Any],
    previous: Sequence[str] = (),
    user_message: str = "",
) -> Facts:
    numbers: set[float] = set()
    minutes: set[float] = set()
    clock: set[float] = set()
    known: set[str] = set()
    by_suffix: dict[str, list[float]] = {}
    for key, value in context.items():
        if not _known(value):
            continue
        known.add(key)
        if isinstance(value, bool):
            continue
        if key.endswith("_time") and isinstance(value, str):
            clock.update(_clock_value(m) for m in _CLOCK.finditer(value))
            continue
        values = [float(value)] if isinstance(value, int | float) else _numbers_in(str(value))
        numbers.update(values)
        parts = key.split("_")
        # minutes_since_break and last_feedback_minutes_ago are durations too.
        suffix = next((u for u in ("minutes", "hours") if u in parts), parts[-1])
        by_suffix.setdefault(suffix, []).extend(values)
        text_value = str(value).strip().lower()
        if suffix == "minutes" or text_value.endswith(("min", "mins", "minutes")):
            minutes.update(values)
        elif suffix == "hours" or text_value.endswith((" h", "hours", "hour")):
            minutes.update(v * 60 for v in values)
    # Directly derivable: differences of two figures of the same kind.
    for suffix, values in by_suffix.items():
        for a, b in itertools.combinations(values, 2):
            diff = abs(a - b)
            numbers.add(diff)
            if suffix == "minutes":
                minutes.add(diff)
            elif suffix == "hours":
                minutes.add(diff * 60)
    # A figure the user's own (fixed) message states may be echoed.
    for m in _WITH_UNIT.finditer(user_message):
        value, unit = _value(m.group(1)), m.group(2).lower()
        numbers.add(value)
        if (scale := _unit_scale(unit)) is not None:
            minutes.add(value * scale)
    numbers.update(_numbers_in(user_message))
    clock.update(_clock_value(m) for m in _CLOCK.finditer(user_message))
    return Facts(numbers, minutes, clock, known, bool(previous), tuple(previous))


def _value(token: str) -> float:
    token = token.lower()
    return float(_WORDS[token]) if token in _WORDS else float(token)


def _unit_scale(unit: str) -> float | None:
    unit = unit.lower().rstrip("s")
    if unit in ("sec",):
        unit = "second"
    return _UNIT_MIN.get(unit)


def _close(value: float, allowed: set[float]) -> bool:
    return any(abs(value - a) < 0.01 for a in allowed)


# An approximate duration is grounded when a known one fits the qualifier:
# "over an hour" (75 minutes known), "almost an hour" (50), "about 20 minutes" (22).
_QUALIFIER = re.compile(
    r"\b(?P<over>over|more than|longer than|past|beyond|upwards of|well over)\s*$|"
    r"\b(?P<under>almost|nearly|just under|close to|not quite|under|less than)\s*$|"
    r"\b(?P<about>about|around|roughly|approximately|some|or so)\s*$",
    re.I,
)
# A short duration offered as a suggestion is not a claim: "try a two-minute tidy",
# "take five minutes". Minutes or seconds only, at most SUGGESTION_MINUTES_MAX.
_SUGGESTING = re.compile(
    r"\b(try|take|taking|have|do|how about|maybe|fancy|grab|go for|what about|enjoy|"
    r"spend|give yourself|give it|just|only|a quick|for)\s+(?:a |an |just |only )?$",
    re.I,
)
SUGGESTION_MINUTES_MAX = 15.0


def _approximately(text: str, start: int, minutes: float, allowed: set[float]) -> bool:
    m = _QUALIFIER.search(text[max(0, start - 16) : start])
    if m is None:
        return False
    if m.group("over"):
        return any(minutes < a <= minutes * 2 for a in allowed)
    if m.group("under"):
        return any(minutes * 0.75 <= a < minutes for a in allowed)
    return any(abs(a - minutes) <= minutes * 0.15 for a in allowed)


def _suggested(text: str, start: int, minutes: float, unit: str) -> bool:
    short = unit.lower().startswith(("min", "sec")) and minutes <= SUGGESTION_MINUTES_MAX
    return short and bool(_SUGGESTING.search(text[max(0, start - 24) : start]))


def _duration_ok(text: str, m: re.Match[str], minutes: float, facts: Facts, unit: str) -> bool:
    return (
        _close(minutes, facts.minutes)
        or _approximately(text, m.start(), minutes, facts.minutes)
        or _suggested(text, m.start(), minutes, unit)
    )


def _span(text: str, start: int, end: int, pad: int = 25) -> str:
    return text[max(0, start - pad) : end + pad].strip()[:80]


def _numeric_violations(  # noqa: PLR0912 - one loop per pattern family
    text: str, facts: Facts, user_message: str = ""
) -> list[Violation]:
    out: list[Violation] = []
    consumed = [False] * len(text)

    def take(start: int, end: int) -> bool:
        if any(consumed[start:end]):
            return False
        consumed[start:end] = [True] * (end - start)
        return True

    for m in _CLOCK.finditer(text):
        if take(m.start(), m.end()) and not _close(_clock_value(m), facts.clock_minutes):
            out.append(_at("ungrounded_time", text, m, m.group(0)))
    for m in _AND_A_HALF.finditer(text):
        if take(m.start(), m.end()):
            minutes = (_value(m.group(1)) + 0.5) * (_unit_scale(m.group(2)) or 1.0)
            if not _duration_ok(text, m, minutes, facts, m.group(2)):
                out.append(_at("ungrounded_duration", text, m, m.group(0)))
    for pattern, value in _DURATION_PHRASES:
        for m in pattern.finditer(text):
            if not take(m.start(), m.end()):
                continue
            if not _duration_ok(text, m, value, facts, "hour"):
                out.append(_at("ungrounded_duration", text, m, m.group(0)))
    echoed = user_message.lower()
    for pattern, bounds in _VAGUE_DURATIONS:
        for m in pattern.finditer(text):
            if not take(m.start(), m.end()) or m.group(0).lower() in echoed:
                continue
            if bounds is None or not any(bounds[0] <= v <= bounds[1] for v in facts.minutes):
                out.append(_at("vague_duration", text, m, m.group(0)))
    for m in _WITH_UNIT.finditer(text):
        if not take(m.start(), m.end()):
            continue
        value, unit = _value(m.group(1)), m.group(2)
        scale = _unit_scale(unit)
        if scale is not None:
            ok = _duration_ok(text, m, value * scale, facts, unit)
            kind = "ungrounded_duration"
        else:
            ok = _close(value, facts.numbers)
            kind = "ungrounded_number"
        if not ok:
            out.append(_at(kind, text, m, m.group(0)))
    for m in _BARE.finditer(text):
        if take(m.start(), m.end()) and not _close(float(m.group(1)), facts.numbers):
            out.append(_at("ungrounded_number", text, m, m.group(0)))
    return out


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
) -> list[Violation]:
    """Every grounding violation in a reply's text, each with its span."""
    facts = prepare(context, previous, user_message)
    out = _numeric_violations(text, facts, user_message)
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
