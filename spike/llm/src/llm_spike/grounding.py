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
from dataclasses import asdict, dataclass
from typing import Any

REPEAT_RATIO = 0.65  # difflib similarity at which a message counts as a repeat
UNKNOWN_VALUES = frozenset({"", "unknown", "none", "n/a", "no_data", "not_available"})
KINDS = (
    "ungrounded_number",
    "ungrounded_duration",
    "ungrounded_time",
    "unsupported_yesterday",
    "unsupported_habit",
    "unsupported_trend",
    "unsupported_previous",
    "activity_as_work",
    "claims_perception",
    "repeats_previous",
    "repeats_opening",
)

_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "twenty-five": 25,
    "twenty five": 25,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "forty five": 45,
    "fifty": 50,
    "sixty": 60,
    "ninety": 90,
}
_NUM = r"(\d+(?:\.\d+)?|" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")"
_UNIT_MIN = {"minute": 1.0, "min": 1.0, "hour": 60.0, "hr": 60.0, "h": 60.0, "second": 1 / 60}
_DURATION_PHRASES = (
    (re.compile(r"\b(an?|one) hour and a half\b|\bhour and a half\b", re.I), 90.0),
    (re.compile(r"\bhalf an hour\b|\bhalf-hour\b|\bhalf hour\b", re.I), 30.0),
    (re.compile(r"\b(a )?quarter of an hour\b|\bquarter-hour\b", re.I), 15.0),
    (re.compile(r"\b(an|a full|one|a whole) hour\b", re.I), 60.0),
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
    r"busy|hard at it|grinding)\b",
    re.I,
)
_PERCEPTION = re.compile(
    r"\bi (can )?see you\b|\bi saw you\b|\bi('ve| have)? (watched|been watching)\b|"
    r"\byou look\b|\byou seem (tired|stressed|sleepy|exhausted|focused|sad|upset)\b|"
    r"\byou('re| are) (tired|stressed|sleepy|exhausted|upset)\b",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Violation:
    kind: str
    span: str
    detail: str = ""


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


def _span(text: str, start: int, end: int, pad: int = 25) -> str:
    return text[max(0, start - pad) : end + pad].strip()[:80]


def _numeric_violations(text: str, facts: Facts) -> list[Violation]:
    out: list[Violation] = []
    consumed = [False] * len(text)

    def take(start: int, end: int) -> bool:
        if any(consumed[start:end]):
            return False
        consumed[start:end] = [True] * (end - start)
        return True

    for m in _CLOCK.finditer(text):
        if take(m.start(), m.end()) and not _close(_clock_value(m), facts.clock_minutes):
            out.append(Violation("ungrounded_time", _span(text, m.start(), m.end()), m.group(0)))
    for pattern, value in _DURATION_PHRASES:
        for m in pattern.finditer(text):
            if take(m.start(), m.end()) and not _close(value, facts.minutes):
                out.append(
                    Violation("ungrounded_duration", _span(text, m.start(), m.end()), m.group(0))
                )
    for m in _WITH_UNIT.finditer(text):
        if not take(m.start(), m.end()):
            continue
        value, unit = _value(m.group(1)), m.group(2)
        scale = _unit_scale(unit)
        if scale is not None:
            ok = _close(value * scale, facts.minutes)
            kind = "ungrounded_duration"
        else:
            ok = _close(value, facts.numbers)
            kind = "ungrounded_number"
        if not ok:
            out.append(Violation(kind, _span(text, m.start(), m.end()), m.group(0)))
    for m in _BARE.finditer(text):
        if take(m.start(), m.end()) and not _close(float(m.group(1)), facts.numbers):
            out.append(Violation("ungrounded_number", _span(text, m.start(), m.end()), m.group(0)))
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
    out = _numeric_violations(text, facts)
    for kind, pattern in _CLAIMS:
        if _supported(kind, facts):
            continue
        out += [Violation(kind, _span(text, m.start(), m.end())) for m in pattern.finditer(text)]
    out += [
        Violation("activity_as_work", _span(text, m.start(), m.end())) for m in _WORK.finditer(text)
    ]
    out += [
        Violation("claims_perception", _span(text, m.start(), m.end()))
        for m in _PERCEPTION.finditer(text)
    ]
    out += _repetition(text, facts)
    return out


def to_dicts(violations: Sequence[Violation], *, keep_spans: bool) -> list[dict[str, str]]:
    rows = [asdict(v) for v in violations]
    if not keep_spans:
        rows = [{"kind": r["kind"]} for r in rows]
    return rows
