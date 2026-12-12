"""The predefined lines Moyena may say, as reviewed data. No Qt.

Every proactive request has a ``Topic`` (decided by the behaviour policy).
Each main topic has about ten short variants here (the rarer ones, a hello
after a quiet stretch, the camera-evidence break offer and the reminder,
about seven); each variant carries one of the character's 12 expressions and
the replies its bubble offers. After a click, a short acknowledgement line
(about nine per reply, also here) answers it.

Voice: a small friend on the desktop. Warm, light, a little playful; never
robotic ("You have been active for N minutes"), never baby talk.

Rules the lines keep (``tests/test_dialogue_catalogue.py`` checks them):

* Accurate words. Computer activity is not proof of work: no line states
  that the user is working, busy or productive (it may *ask* "Still
  working?"). Nothing claims to know how the user feels, how tired they are,
  their health or their posture; a stretch or a pause is only ever offered.
  A quiet computer is not proof that anyone left, so only a camera-confirmed
  return (``GREET_RETURN``) says "welcome back". No line says what the user
  is doing or how well.
* Promises that hold. "I'll stay quiet" only answers Don't disturb (shown
  as "Quiet time" on the bubble; it holds everything proactive for
  ``{quiet}``); "I'll ask again" only answers Remind me later (offered only
  while a re-offer is left).
* Numbers only through placeholders. No line has a digit or a number word;
  every duration is a placeholder the app fills in, and a topic may use only
  the one it has. The two elapsed times, ``{minutes}`` for
  ``CHECK_IN_ACTIVE`` and ``{duration}`` for ``BREAK_SESSION``, are the
  activity time the policy measured for the current session when the bubble
  shows (``elapsed_minutes``: rounded down, never more than was measured),
  so a bubble held back by a cooldown or quiet time still says the real
  time. When that figure is uncertain the app picks a variant without the
  placeholder (``LineChooser.choose``), so every such topic keeps at least
  two of those. ``{snooze}`` for the Remind me later answer and ``{quiet}``
  for the Don't disturb answer say what the app will do, so they come from
  its settings.
* Varied: no line twice in a topic, no two variants of a topic opening with
  the same two words, at most a third of them with "!" (never "!!"), at most
  two playful sounds ("psst", "hehe") per topic, no emoji.
* Short: a line fits a small bubble (``MAX_LINE``, with the longest
  durations it can be given: ``ELAPSED_LIMIT`` for the elapsed times, the
  settings' bounds for the others), a label a small button.
* Lead-ins are data. A line may mark its opening interjection (``lead``:
  "Psst\u2026", "Hi again.", "Hehe,") for the bubble to set apart; it is
  exactly how the text starts, a few words ending before a space, with no
  placeholder. The bubble never guesses one from the text.
* Plain text only. The bubble draws text literally; markup is not markup.
  The only character outside ASCII is the ellipsis.
* No line is said twice in a row (``LineChooser``).

Nothing from the user or a model is inserted into a line.
"""

from __future__ import annotations

import random
import re
import string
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
    text: str  # may hold {minutes}, {duration}, {snooze} or {quiet} (see above)
    expression: Expression
    replies: tuple[Reply, ...] = ()
    # The line's lead-in ("Psst\u2026", "Hehe,"), if it has one: exactly how
    # the text starts, drawn in the bubble's accent (``lead_in``).
    lead: str = ""


REPLY_LABELS: dict[Reply, str] = {
    R.STILL_WORKING: "Still working",
    R.JUST_BROWSING: "Just browsing",
    R.DONT_DISTURB: "Quiet time",  # the Don't disturb reply (Reply.DONT_DISTURB)
    R.TAKE_BREAK: "Take a break",
    R.REMIND_LATER: "Remind me later",
    R.SKIP: "Skip",
}

_CHECK = (R.STILL_WORKING, R.JUST_BROWSING, R.DONT_DISTURB)
_BREAK = (R.TAKE_BREAK, R.REMIND_LATER, R.SKIP)

CATALOGUE: dict[Topic, tuple[Line, ...]] = {
    # Camera on: it saw the user leave and come back. The only topic that
    # may say the user is back.
    Topic.GREET_RETURN: (
        Line("Welcome back!", E.HAPPY),
        Line("Oh, you're back!", E.EXCITED),
        Line("Hey, welcome back.", E.HAPPY),
        Line("There you are!", E.EXCITED),
        Line("I saved your spot. Welcome back.", E.PLAYFUL),
        Line("Look who's here. Hi again.", E.PLAYFUL),
        Line("Hello, hello. Good to see you.", E.HAPPY, lead="Hello, hello."),
        Line("Yay, company again.", E.EXCITED),
        Line("Hi again. I was just daydreaming.", E.THINKING, lead="Hi again."),
        Line("Hi, hi. Missed you a little.", E.PLAYFUL, lead="Hi, hi."),
    ),
    # Unlocked or woke after a while. Nobody is said to have left, and the
    # camera may be off, so nothing is "seen".
    Topic.GREET_RESUMED: (
        Line("Hello again!", E.HAPPY),
        Line("Oh, hi! Ready when you are.", E.HAPPY, lead="Oh, hi!"),
        Line("Hi there.", E.PLAYFUL),
        Line("Oh, we're up and running. Hi!", E.SURPRISED),
        Line("Hey, hey. Good to have company.", E.HAPPY, lead="Hey, hey."),
        Line("Lights on again. Hello.", E.PLAYFUL),
        Line("I had a little nap. Hello.", E.SLEEPY),
        Line("Right where we left off? Hi.", E.CURIOUS),
        Line("Hello, friend. I'm right here.", E.HAPPY),
        Line("Ta-da, still here. Hi.", E.PLAYFUL, lead="Ta-da,"),
    ),
    # Active for ``check_in_after``. A question, never a statement of work.
    Topic.CHECK_IN_ACTIVE: (
        Line("Psst\u2026 still at it?", E.CURIOUS, _CHECK, lead="Psst\u2026"),
        Line("How's it going over there?", E.HAPPY, _CHECK),
        Line("{minutes} already! Still working?", E.SURPRISED, _CHECK),
        Line("Just checking in. All good?", E.NEUTRAL, _CHECK),
        Line("It's been {minutes}. Still working, or just browsing?", E.CURIOUS, _CHECK),
        Line("Knock knock. Still busy with something?", E.PLAYFUL, _CHECK, lead="Knock knock."),
        Line("That's {minutes} of clicks and keys. Still going?", E.PLAYFUL, _CHECK),
        Line("Quick hello after {minutes}. Still working?", E.HAPPY, _CHECK),
        Line("Sorry to pop in. Everything okay?", E.CURIOUS, _CHECK),
        Line("Time check: {minutes} so far. Carrying on?", E.THINKING, _CHECK, lead="Time check:"),
    ),
    # Input again after a long quiet stretch. Reading looks the same, so no
    # "welcome back" and no "where were you". Rarer: fewer variants.
    Topic.CHECK_IN_RESUMED: (
        Line("Hello again. It was quiet here for a while.", E.HAPPY),
        Line("Oh, hi. The computer was quiet for a bit.", E.PLAYFUL),
        Line("Hi. I kept your spot warm.", E.HAPPY),
        Line("Oh! Hello there.", E.SURPRISED),
        Line("Hey, hi. I was just humming to myself.", E.PLAYFUL, lead="Hey, hi."),
        Line("Mm, I nearly dozed off. Hi!", E.SLEEPY, lead="Mm,"),
        Line("Hi again. I've been counting clouds.", E.THINKING, lead="Hi again."),
        Line("Hello, hello. I'm still here.", E.HAPPY, lead="Hello, hello."),
    ),
    # Active for ``session_limit``: an offer, never a verdict on the user.
    Topic.BREAK_SESSION: (
        Line(
            "A little breather? It's been {duration}.", E.CURIOUS, _BREAK, lead="A little breather?"
        ),
        Line("How about a tiny stretch?", E.PLAYFUL, _BREAK),
        Line("Want to pause for a moment?", E.THINKING, _BREAK),
        Line("{duration} already! Want a little break?", E.SURPRISED, _BREAK),
        Line("That's {duration} of screen time. Break, maybe?", E.HAPPY, _BREAK),
        Line("Maybe stand up and wiggle a bit?", E.PLAYFUL, _BREAK),
        Line("{duration} went by. Fancy a short pause?", E.THINKING, _BREAK),
        Line("Psst. Want to step away for a bit?", E.CURIOUS, _BREAK, lead="Psst."),
        Line("Good moment for a water refill?", E.HAPPY, _BREAK),
        Line("Shall we look out a window together?", E.CURIOUS, _BREAK),
    ),
    # Camera fatigue evidence: the words claim nothing about the user and
    # name no time. Rarer: fewer variants.
    Topic.BREAK_FATIGUE: (
        Line("How about a short break?", E.CONCERNED, _BREAK),
        Line("Maybe a good moment for a little pause?", E.CURIOUS, _BREAK),
        Line("Fancy a little breather?", E.HAPPY, _BREAK),
        Line("Pause for a sip of water?", E.HAPPY, _BREAK),
        Line("A tiny stretch, maybe?", E.PLAYFUL, _BREAK),
        Line("Shall we take a quiet moment?", E.THINKING, _BREAK),
        Line("Psst. Break, anyone?", E.PLAYFUL, _BREAK, lead="Psst."),
    ),
    # The user asked to be reminded. When the reminder comes depends on the
    # policy, so no time is named. Rarer: fewer variants.
    Topic.BREAK_REMINDER: (
        Line(
            "Here's your reminder: a little break?", E.CURIOUS, _BREAK, lead="Here's your reminder:"
        ),
        Line("Reminder time! Ready for a short break?", E.HAPPY, _BREAK),
        Line("As promised, I'm back. Break now?", E.PLAYFUL, _BREAK),
        Line("Knock knock. It's your break reminder.", E.PLAYFUL, _BREAK, lead="Knock knock."),
        Line("Okay, later is now. Little break?", E.HAPPY, _BREAK),
        Line("Ding! That's the reminder you asked for.", E.EXCITED, _BREAK, lead="Ding!"),
        Line("You said later, so here I am. Break time?", E.CURIOUS, _BREAK),
    ),
}

# What Moyena says after a click, with its face for the little reaction.
# Only Don't disturb promises quiet and only Remind me later promises to ask
# again: the other answers change nothing that a line could promise.
ACKNOWLEDGEMENTS: dict[Reply, tuple[Line, ...]] = {
    R.STILL_WORKING: (
        Line("Got it. Carry on!", E.HAPPY),
        Line("Hehe, okay. I'll be right here.", E.PLAYFUL, lead="Hehe,"),
        Line("Gotcha. I'll keep you company.", E.HAPPY),
        Line("Alright, go get 'em.", E.EXCITED),
        Line("Okay. Good luck with it.", E.HAPPY),
        Line("Cool cool. I'll just sit here.", E.PLAYFUL, lead="Cool cool."),
        Line("Thanks for letting me know.", E.NEUTRAL),
        Line("Righto. Back to it, then.", E.HAPPY),
        Line("Understood. Cheering from the corner.", E.EXCITED),
    ),
    R.JUST_BROWSING: (
        Line("Enjoy!", E.PLAYFUL),
        Line("Have fun!", E.HAPPY),
        Line("Happy browsing.", E.HAPPY),
        Line("Ooh, nice. Browse away.", E.EXCITED, lead="Ooh, nice."),
        Line("Okay, wander freely.", E.PLAYFUL),
        Line("Sounds nice. I'll hang out here.", E.HAPPY),
        Line("Fair enough. I'll be here.", E.NEUTRAL),
        Line("Got it. Hope you find something fun.", E.CURIOUS),
        Line("Alright, enjoy the scenery.", E.PLAYFUL),
    ),
    R.DONT_DISTURB: (
        Line("No worries. I'll stay quiet.", E.SLEEPY),
        Line("Okay, I'll stay quiet for {quiet}.", E.NEUTRAL),
        Line("Shh. Quiet for {quiet}.", E.SLEEPY, lead="Shh."),
        Line("Got it. Not a peep for {quiet}.", E.PLAYFUL),
        Line("Zipping my lips for {quiet}.", E.PLAYFUL),
        Line("Understood. I'll be very quiet.", E.NEUTRAL),
        Line("Sure thing. I'll hush for {quiet}.", E.HAPPY),
        Line("I'll keep to myself for {quiet}.", E.SLEEPY),
        Line("Of course. Silent as a cloud for {quiet}.", E.PLAYFUL),
    ),
    R.TAKE_BREAK: (
        Line("Enjoy your break!", E.HAPPY),
        Line("Good idea. See you soon.", E.HAPPY),
        Line("Go stretch. I'll guard the desktop!", E.EXCITED),
        Line("Yay, break time.", E.EXCITED, lead="Yay,"),
        Line("Take your time. I'll be here.", E.HAPPY),
        Line("Nice. The desktop's in good hands.", E.PLAYFUL),
        Line("Off you go. I'll hold the fort.", E.PLAYFUL),
        Line("Have fun out there. No rush.", E.HAPPY),
        Line("Lovely. I'll be floating right here.", E.HAPPY),
    ),
    # Only offered while the policy has a re-offer left (``speech.present``).
    R.REMIND_LATER: (
        Line("Sure, I'll ask again in {snooze}.", E.HAPPY),
        Line("Okay, in {snooze} then.", E.NEUTRAL),
        Line("Deal! See you in {snooze}.", E.HAPPY, lead="Deal!"),
        Line("No problem. I'll check back in {snooze}.", E.HAPPY),
        Line("Got it. Back in {snooze}.", E.PLAYFUL),
        Line("Noted. Setting a little timer for {snooze}.", E.THINKING),
        Line("Later it is. I'll pop up in {snooze}.", E.PLAYFUL),
        Line("Sure thing. I'll nudge you in {snooze}.", E.HAPPY),
        Line("Alright. I'll knock again in {snooze}.", E.PLAYFUL),
    ),
    R.SKIP: (
        Line("Okay.", E.NEUTRAL),
        Line("No problem.", E.HAPPY),
        Line("Fair enough. Maybe another time.", E.NEUTRAL),
        Line("Got it, no break for now.", E.THINKING),
        Line("Alright. Carry on.", E.HAPPY),
        Line("Sure thing.", E.HAPPY),
        Line("No break? Okay, your call.", E.PLAYFUL),
        Line("All good. I'll just float here.", E.PLAYFUL),
        Line("Righto, skipping it.", E.NEUTRAL),
    ),
}


def duration_phrase(minutes: float) -> str:
    """Plain English for a whole number of minutes: "25 minutes", "an hour",
    "2 hours", "1 hour 30 minutes"."""
    m = max(1, round(minutes))
    hours, rest = divmod(m, 60)

    def unit(n: int, name: str) -> str:
        return f"{n} {name}" if n == 1 else f"{n} {name}s"

    if not hours:
        return unit(rest, "minute")
    if not rest:
        return "an hour" if hours == 1 else unit(hours, "hour")
    return f"{unit(hours, 'hour')} {unit(rest, 'minute')}"


# The placeholders that say how long the user has been active (measured, not
# a setting), and the longest such time a line may say, in minutes. Pauses
# shorter than ``break_resets_session`` count as part of a session, so the
# longer it runs, the more of it may be time nobody was at the computer:
# past a few hours the figure is not said as fact.
ELAPSED_FIELDS = frozenset({"minutes", "duration"})
ELAPSED_LIMIT = 240


def elapsed_minutes(seconds: float | None, threshold: float) -> int | None:
    """The measured activity time a line may say, in whole minutes, or None
    when it is uncertain and the line must not name a time at all.

    ``seconds`` is the policy's own measure of the current session
    (``BehaviourPolicy.session_seconds``) when the bubble shows;
    ``threshold`` the setting, in seconds, that made the offer
    (``check_in_after`` or ``session_limit``).

    Rounded down, never up: whole minutes below an hour, and from an hour on
    to the nearest five minutes below ("1 hour 25 minutes", never "1 hour 27
    minutes"). Uncertain, so None:

    * no session is known (``seconds`` None or not above 0);
    * less than ``threshold`` measured: the measure and the offer disagree;
    * more than ``ELAPSED_LIMIT`` minutes after rounding.

    The session never spans time the app could not observe: a sleep, or a
    stall between engine ticks, ends it (``BehaviourPolicy.note_sleep``), and
    a locked screen counts as idle, so a lock of ``break_resets_session``
    ends it too; a shorter one is a short pause like any other, which the
    policy's continuous-activity measure includes by design. A clock that
    missed a sleep can only make the figure smaller. A session that just
    ended reads as no session (0 s)."""
    if seconds is None or seconds <= 0 or seconds < threshold:
        return None
    minutes = int(seconds // 60)
    if minutes >= 60:
        minutes -= minutes % 5
    if minutes < 1 or minutes > ELAPSED_LIMIT:
        return None
    return minutes


@dataclass(frozen=True, slots=True)
class Durations:
    """The minutes behind the placeholders. Each is filled in as a phrase
    ("25 minutes", "an hour"), so a line never adds a unit of its own.

    ``check_in`` and ``session`` are the measured activity time
    (``elapsed_minutes``), or None when it is uncertain: then no line with
    that placeholder may be rendered (``LineChooser.choose`` leaves them
    out). ``snooze`` and ``quiet`` are the app's own settings."""

    check_in: float | None = 25.0  # {minutes}: measured, for CHECK_IN_ACTIVE
    session: float | None = 60.0  # {duration}: measured, for BREAK_SESSION
    snooze: float = 10.0  # {snooze}: remind_later_minutes
    quiet: float = 60.0  # {quiet}: do_not_disturb_minutes

    def values(self) -> dict[str, str]:
        out = {"snooze": duration_phrase(self.snooze), "quiet": duration_phrase(self.quiet)}
        if self.check_in is not None:
            out["minutes"] = duration_phrase(self.check_in)
        if self.session is not None:
            out["duration"] = duration_phrase(self.session)
        return out


def placeholders(text: str) -> frozenset[str]:
    """The placeholder names in a line's text ("minutes", "quiet", ...)."""
    return frozenset(name for _lit, name, _spec, _conv in string.Formatter().parse(text) if name)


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


def lead_in(line: Line, text: str) -> str:
    """The lead-in of ``line`` as it starts its rendered ``text`` (``render``),
    or "" when it has none (or the text no longer starts with it)."""
    lead = plain_text(line.lead)
    return lead if lead and text.startswith(lead + " ") else ""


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

    def choose(self, topic: Topic, leave_out: frozenset[str] = frozenset()) -> Line:
        """A variant for ``topic``; with ``leave_out``, only one without any
        of those placeholders (``ELAPSED_FIELDS`` when the time is uncertain)."""
        lines = self._catalogue[topic]
        if leave_out:
            lines = tuple(x for x in lines if not placeholders(x.text) & leave_out)
        return self._pick(topic, lines)

    def acknowledgement(self, reply: Reply) -> Line:
        return self._pick(reply, self._acks[reply])
