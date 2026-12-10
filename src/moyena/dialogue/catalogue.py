"""The predefined lines Moyena may say, as reviewed data. No Qt.

Every proactive request has a ``Topic`` (decided by the behaviour policy).
Each topic has a few short variants here; each variant carries one of the
character's 12 expressions and the replies its bubble offers. After a click,
a short acknowledgement line (also here) answers it.

Rules the lines keep (``tests/test_dialogue_catalogue.py`` checks them):

* Accurate words. Computer activity is not proof of work: the system says
  "active", never that the user is working (it may *ask* "Still working?").
  A quiet computer is not proof that anyone left, so only a camera-confirmed
  return says "welcome back". Nothing claims to know how the user feels.
* Short: a line fits a small bubble (``MAX_LINE``), a label a small button.
* Plain text only. The bubble draws text literally; markup is not markup.
* No line is said twice in a row (``LineChooser``).

The only free values are durations computed by the app from its own
settings (``{minutes}``, ``{duration}``, ``{snooze}``, ``{quiet}``); nothing
from the config, the user or a model is inserted into a line.
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

from moyena.appearance.expressions import Expression
from moyena.dialogue.feedback import Reply
from moyena.state.schema import Topic

E = Expression
R = Reply

MAX_LINE = 80  # characters, after the durations are filled in
MAX_LABEL = 16


@dataclass(frozen=True, slots=True)
class Line:
    text: str  # may hold {minutes}, {duration}, {snooze} or {quiet}
    expression: Expression
    replies: tuple[Reply, ...] = ()


REPLY_LABELS: dict[Reply, str] = {
    R.STILL_WORKING: "Still working",
    R.JUST_BROWSING: "Just browsing",
    R.DONT_DISTURB: "Don't disturb",
    R.TAKE_BREAK: "Take a break",
    R.REMIND_LATER: "Remind me later",
    R.SKIP: "Skip",
}

_CHECK = (R.STILL_WORKING, R.JUST_BROWSING, R.DONT_DISTURB)
_BREAK = (R.TAKE_BREAK, R.REMIND_LATER, R.SKIP)

CATALOGUE: dict[Topic, tuple[Line, ...]] = {
    # Camera on: it saw the user leave and come back.
    Topic.GREET_RETURN: (
        Line("Welcome back!", E.HAPPY),
        Line("Oh, welcome back!", E.EXCITED),
        Line("Hi again! Welcome back.", E.HAPPY),
    ),
    # Unlocked or woke after a while. Nobody is said to have left.
    Topic.GREET_RESUMED: (
        Line("Hello again!", E.HAPPY),
        Line("Oh, hi! Ready when you are.", E.HAPPY),
        Line("Hi there!", E.PLAYFUL),
    ),
    Topic.CHECK_IN_ACTIVE: (
        Line("You've been active for {minutes} minutes. Still working?", E.CURIOUS, _CHECK),
        Line("{minutes} minutes of activity so far! Still working?", E.HAPPY, _CHECK),
        Line(
            "Hi! The computer's been busy for {minutes} minutes. Still working?", E.CURIOUS, _CHECK
        ),
    ),
    # Input again after a long quiet stretch. Reading looks the same, so no
    # "welcome back" and no "where were you".
    Topic.CHECK_IN_RESUMED: (
        Line("Hello again! It was quiet here for a while.", E.HAPPY),
        Line("Oh, hi! The computer was quiet for a bit.", E.PLAYFUL),
        Line("Hi! I kept your spot warm.", E.HAPPY),
    ),
    Topic.BREAK_SESSION: (
        Line("{duration} already! Want to take a little break?", E.SURPRISED, _BREAK),
        Line("You've been active for {duration}. Time for a short break?", E.CURIOUS, _BREAK),
        Line("{duration} of activity! How about a stretch?", E.HAPPY, _BREAK),
    ),
    # Camera fatigue evidence: the words claim nothing about the user.
    Topic.BREAK_FATIGUE: (
        Line("How about a short break?", E.CONCERNED, _BREAK),
        Line("Maybe a good moment for a little pause?", E.CURIOUS, _BREAK),
    ),
    Topic.BREAK_REMINDER: (
        Line("Here's your reminder: a little break?", E.CURIOUS, _BREAK),
        Line("Reminder time! Ready for a short break?", E.HAPPY, _BREAK),
    ),
}

# What Moyena says after a click, with its face for the little reaction.
ACKNOWLEDGEMENTS: dict[Reply, tuple[Line, ...]] = {
    R.STILL_WORKING: (Line("Got it. Carry on!", E.HAPPY), Line("Okay! I'll be here.", E.HAPPY)),
    R.JUST_BROWSING: (Line("Enjoy!", E.PLAYFUL), Line("Have fun!", E.HAPPY)),
    R.DONT_DISTURB: (
        Line("Okay, I'll stay quiet for {quiet}.", E.SLEEPY),
        Line("Shh. Quiet for {quiet}.", E.SLEEPY),
    ),
    R.TAKE_BREAK: (Line("Enjoy your break!", E.HAPPY), Line("Good idea. See you soon!", E.HAPPY)),
    R.REMIND_LATER: (
        Line("Sure, I'll ask again in {snooze}.", E.HAPPY),
        Line("Okay, in {snooze} then.", E.NEUTRAL),
    ),
    R.SKIP: (Line("Okay!", E.NEUTRAL), Line("No problem.", E.HAPPY)),
}


def duration_phrase(minutes: float) -> str:
    """Plain English for a whole number of minutes: "an hour", "25 minutes"."""
    m = max(1, round(minutes))
    if m == 60:
        return "an hour"
    if m % 60 == 0:
        return f"{m // 60} hours"
    return "1 minute" if m == 1 else f"{m} minutes"


@dataclass(frozen=True, slots=True)
class Durations:
    """The app's own settings, in minutes, for the placeholders."""

    check_in: float = 25.0
    session: float = 60.0
    snooze: float = 10.0
    quiet: float = 60.0

    def values(self) -> dict[str, str]:
        return {
            "minutes": str(max(1, round(self.check_in))),
            "duration": duration_phrase(self.session),
            "snooze": duration_phrase(self.snooze),
            "quiet": duration_phrase(self.quiet),
        }


# Characters a bubble never draws: control characters (other than plain
# spaces) and the bidirectional overrides and isolates that can disguise text.
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")


def plain_text(text: str, limit: int = 160) -> str:
    """Text as a bubble shows it: no control or bidi-override characters, runs
    of whitespace as one space, at most ``limit`` characters. Markup and
    links stay literal characters; nothing is interpreted."""
    text = _BIDI.sub("", text)
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Zl", "Zp") else ch for ch in text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "\u2026"
    return text


def render(line: Line, durations: Durations) -> str:
    """The line's text with its durations filled in, first letter capitalised."""
    text = line.text.format_map(durations.values())
    text = text[:1].upper() + text[1:]
    return plain_text(text)


class LineChooser:
    """Picks a variant for a topic or reply, never the line it said last
    (per topic, and the very last line overall), when another one exists.
    Seeded, so a run can be replayed."""

    def __init__(
        self,
        seed: int | None = None,
        catalogue: Mapping[Topic, tuple[Line, ...]] = CATALOGUE,
        acknowledgements: Mapping[Reply, tuple[Line, ...]] = ACKNOWLEDGEMENTS,
    ) -> None:
        self._rng = random.Random(seed)
        self._catalogue = catalogue
        self._acks = acknowledgements
        self._last: dict[object, Line] = {}
        self._previous: Line | None = None  # the last line chosen, any topic

    def _pick(self, key: object, lines: tuple[Line, ...]) -> Line:
        if not lines:
            raise KeyError(f"no lines for {key!r}")
        fresh = [x for x in lines if x is not self._last.get(key) and x is not self._previous]
        line = self._rng.choice(fresh or list(lines))
        self._last[key] = line
        self._previous = line
        return line

    def choose(self, topic: Topic) -> Line:
        return self._pick(topic, self._catalogue[topic])

    def acknowledgement(self, reply: Reply) -> Line:
        return self._pick(reply, self._acks[reply])
